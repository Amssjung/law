"""R14-I 只生成一次，原始回答同时用于旧版和局部出处核对。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14d.score import directions
from scripts.r14g import handoff
from scripts.r14g.collect import Trial
from scripts.r14i import attribution
from scripts.r14k import collect as previous
from scripts.r14l import review as local

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "2e5efff12662ad8c1b9ee64674dd9bf94e2bef5c73575a2f161b34b4c092bd43"
SOURCES = (*previous.SOURCES, "scripts/r14l/examples.txt", "scripts/r14l/protocol.md",
           "scripts/r14l/context.py", "scripts/r14l/review.py", "scripts/r14l/collect.py")
KINDS = ("full", "limited", "leading", "counter", "correction", "conflict", "withdrawn", "other")


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("新题摘要变化")
    prior = previous.previous
    used = {s for suite in (previous, prior, prior.previous, prior.previous.previous)
            for half in suite.trials() for p in half for s in (p.claim, *p.texts)}
    halves, counts = [[], []], Counter()
    for n, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, a, b, *quotes, labels = line.split("|")
        parts = attribution.split(claim)
        fields = (claim, *quotes)
        if (not all(fields) or len(fields) != 9 or len(set(fields)) != len(fields) or used.intersection(fields)
                or not parts or tuple(t.text for t in parts) != (a, b) or len(labels.split()) != 8
                or any(len(mark) != 2 or set(mark) - set("支反缺争停") for mark in labels.split())):
            raise ValueError(f"第 {n} 组预检失败")
        used.update(fields)
        stratum = (group, parts[0].actor == parts[1].actor)
        half = counts[stratum]
        counts[stratum] += 1
        pairs = [(kind, quote, quotes[-1]) for kind, quote in zip(KINDS[:-1], quotes[:-1], strict=True)]
        pairs.append(("opposed", quotes[0], quotes[3]))
        for i, (kind, x, y) in enumerate(pairs):
            key = exp.digest("|".join((claim, x, y)))[:16]
            for swap in (0, 1):
                texts = (x, y) if (i + n + swap) % 2 else (y, x)
                halves[half].append(Trial(n, group, claim, texts, key, swap, kind))
    if (len(counts) != 6 or set(counts.values()) != {2}
            or len({p.identity for h in halves for p in h}) != 192):
        raise ValueError("案组不完整")
    return [sorted(h, key=lambda p: exp.digest(str(p.identity))) for h in halves]


def exercise(p, model, observe):
    case = f"r14l/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, text) for text in p.texts))
    task = panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)
    rows = {}

    def current():
        return task, review.Access(True, True)

    def ask(role, claim, text):
        if role in rows or len(rows) >= 2:
            raise ValueError("重复请求或预算超限")
        fields = dict(key=p.key, swap=p.swap, role=role, method="pages", prompt_sha256=exp.digest(text))
        rows[role] = observe(fields, text)
        return handoff.Receipt(task, role, directions(rows[role]), claim)

    result = local.execute(task, current, ask, reverse_parts=bool(p.swap))
    if result is None and not any("error" in row for row in rows.values()):
        raise ValueError("回执或任务不符")
    return result, rows


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, trials=384, max_per_strategy=2)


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
    print("frozen", verify(folder), "384 trials")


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
            _, rows = exercise(p, model, observe)
            count += len(rows)
            if i % 12 == 0:
                print("block", index, model, i, "/ 96 trials", count, "requests", flush=True)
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
