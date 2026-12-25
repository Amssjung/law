"""回环采集与离线回放共用任务调度。各策略只取得自己发起的请求。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14d.score import directions
from scripts.r14g import collect as prior, handoff
from scripts.r14h import routing

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "7979192ba6dc73157c64b623747442b7d43a103e19ab5055c6c972e053144427"
SOURCES = (*prior.SOURCES, "scripts/r14g/handoff.py", "scripts/r14g/onepass.py",
           "scripts/r14h/routing.py", "scripts/r14h/collect.py", "scripts/r14h/examples.txt",
           "scripts/r14h/protocol.md")
MODES = (routing.SINGLE, routing.SPLIT, routing.ADAPTIVE)


def tagged(ref, text):
    return text if ref == "-" else f"【{ref}】{text}"


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("新题摘要变化")
    older = [p for half in prior.prior.trials() for _, p in half]
    older.extend(p for half in prior.trials() for p in half)
    used = {s for p in older for s in (p.claim, *p.texts)}
    halves, counts = [[], []], Counter()
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, first, second, full, no, denied, left, right, other, x, y, hard, marks = line.split("|")
        fields = (claim, full, no, left, right, other, hard)
        if (not all(fields) or len(set(fields)) != len(fields) or used.intersection(fields)
                or denied not in ("1", "2") or len(marks) != 3 or set(marks) - set("支反缺")):
            raise ValueError(f"第 {family} 组缺项或重复")
        used.update(fields)
        parts = routing.facts.split(claim)
        if not parts or tuple(p.text for p in parts) != (first, second):
            raise ValueError(f"第 {family} 组命题无法按预标拆分")
        half = counts[group] % 2
        counts[group] += 1
        link = "missing" if "-" in (x, y) else "same" if x == y else "different"
        pairs = (("full", full, other), ("counter", no, other), ("conflict", full, no),
                 ("partial", left if family % 2 else right, other),
                 (link, tagged(x, left), tagged(y, right)), ("complex", hard, other))
        for i, (kind, a, b) in enumerate(pairs):
            key = exp.digest("|".join((claim, a, b)))[:16]
            for swap in (0, 1):
                texts = (a, b) if (family + i + swap) % 2 == 0 else (b, a)
                halves[half].append(prior.Trial(family, group, claim, texts, key, swap, kind))
    if (len(counts) != 3 or set(counts.values()) != {4}
            or len({p.identity for half in halves for p in half}) != 144):
        raise ValueError("题次或分层不完整")
    return [sorted(half, key=lambda p: exp.digest(str(p.identity))) for half in halves]


def task_for(p, model):
    case = f"r14h/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)


def exercise(p, model, observe):
    task = task_for(p, model)
    rows, results, calls = {}, {}, {}
    order = MODES if (p.family + p.swap) % 2 else (routing.SPLIT, routing.SINGLE, routing.ADAPTIVE)

    def ask(role, claim, text):
        if role in calls[mode] or len(calls[mode]) >= 2:
            raise ValueError("重复或超过两次调用")
        calls[mode].append(role)
        fields = dict(key=p.key, swap=p.swap, role=role, method="pages", prompt_sha256=exp.digest(text))
        if role not in rows:
            rows[role] = observe(fields, text)
        if any(rows[role].get(k) != v for k, v in fields.items()):
            raise ValueError("共享请求内容不一致")
        return handoff.Receipt(task, role, directions(rows[role]), claim)

    for mode in order:
        calls[mode] = []
        results[mode] = routing.execute(task, lambda: (task, review.Access(True, True)), ask, mode,
                                        reverse_parts=bool(p.swap))
        if results[mode] is None and not any("error" in rows[r] for r in calls[mode]):
            raise ValueError("任务或授权校验失败")
    return results, calls, rows


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, trials=288, max_per_strategy=2)


def verify(folder):
    data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(data, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(data, sort_keys=True))


def freeze(folder):
    for model in exp.WEIGHTS:
        runner.require_model(model)
    for half in trials():
        for p in half:
            exercise(p, exp.SMALL, lambda fields, text: dict(**fields, answer={"A": "不足", "B": "不足"}))
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "288 trials, shared baselines + conditional review")


def run(folder, index):
    seal = verify(folder)
    model, half = exp.BLOCKS[index]
    runner.require_model(model)
    with (folder / f"block-{index}.jsonl").open("x", encoding="utf-8") as out:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

        def observe(fields, text):
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("本机权重变化")
            row = dict(**fields, **runner.observe(model, text, "pages"))
            write(row)
            return row

        write(dict(manifest=seal, block=index, model=model))
        count = 0
        for i, p in enumerate(trials()[half], 1):
            _, _, rows = exercise(p, model, observe)
            count += len(rows)
            if i % 12 == 0:
                print("block", index, model, i, "/ 72 trials", count, "requests", flush=True)
        runner.require_model(model)
        verify(folder)
        write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("freeze", "all", "0", "1", "2", "3"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.folder)
    else:
        for index in range(len(exp.BLOCKS)) if args.action == "all" else (int(args.action),):
            run(args.folder, index)
