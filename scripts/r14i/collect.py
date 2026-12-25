"""两种核对目标分别建案，仅在同案同轮内共享相同模型请求。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14d.score import directions
from scripts.r14g import handoff
from scripts.r14h import collect as previous
from scripts.r14i import attribution, policy

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "c54cecbac4ee8415e9143f96c4e532e7c119eb174a162002c61092f61f7c526d"
SOURCES = (*previous.SOURCES, "scripts/r14i/examples.txt", "scripts/r14i/protocol.md",
           "scripts/r14i/attribution.py", "scripts/r14i/policy.py", "scripts/r14i/collect.py")


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("题集摘要不符")
    used = {s for suite in (previous, previous.prior) for half in suite.trials()
            for p in half for s in (p.claim, *p.texts)}
    counts, halves = Counter(), [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, a, b, c, full, no, index, switch, opposite, weak, other = line.split("|")
        joint = a + "且" + c
        fields = (claim, joint, full, no, switch, opposite, weak, other)
        if not all(fields) or index not in ("1", "2") or len(set(fields)) != 8 or used.intersection(fields):
            raise ValueError(f"案组 {family} 缺项或重复")
        used.update(fields)
        for text, expected in ((claim, (a, b)), (joint, (a, c))):
            parts = attribution.split(text)
            if not parts or tuple(item.text for item in parts) != expected:
                raise ValueError(f"案组 {family} 的动作与预标不符")
        half = counts[group] % 2
        counts[group] += 1
        pairs = ((claim, "full", full, other), (claim, "counter", no, other),
                 (claim, "conflict", full, no), (claim, "switch", switch, other),
                 (claim, "opposite", opposite, other), (claim, "weak", weak, other),
                 (joint, "joint_partial", switch, full), (joint, "joint_counter", opposite, other),
                 (joint, "joint_conflict", switch, opposite))
        for i, (target, kind, first, second) in enumerate(pairs):
            key = exp.digest("|".join((target, first, second)))[:16]
            for swap in (0, 1):
                texts = (first, second) if (family + i + swap) % 2 else (second, first)
                halves[half].append(previous.prior.Trial(family, group, target, texts, key, swap, kind))
    if (len(counts) != 3 or set(counts.values()) != {4}
            or len({p.identity for h in halves for p in h}) != 216):
        raise ValueError("分层或题次不完整")
    return [sorted(h, key=lambda p: exp.digest(str(p.identity))) for h in halves]


def task_for(p, model):
    case = f"r14i/{p.family}/{exp.digest(p.claim)[:16]}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, text) for text in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)


def exercise(p, model, observe):
    task = task_for(p, model)
    calls, results, rows = {}, {}, {}
    offset = (int(p.key[-1], 16) + p.swap) % len(policy.MODES)
    order = policy.MODES[offset:] + policy.MODES[:offset]

    def ask(role, claim, text):
        if role in calls[mode] or len(calls[mode]) >= 2:
            raise ValueError("重复或超过预算")
        fields = dict(key=p.key, swap=p.swap, role=role, method="pages", prompt_sha256=exp.digest(text))
        calls[mode].append(role)
        if role not in rows:
            rows[role] = observe(fields, text)
        if any(rows[role].get(k) != v for k, v in fields.items()):
            raise ValueError("共享请求不对应")
        return handoff.Receipt(task, role, directions(rows[role]), claim)

    for mode in order:
        calls[mode] = []
        result = policy.execute(task, lambda: (task, review.Access(True, True)), ask, mode,
                                reverse_parts=bool(p.swap))
        if result is None and not any("error" in rows[r] for r in calls[mode]):
            raise ValueError("虚构任务交接失败")
        results[mode] = result
    return results, calls, rows


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, trials=432, max_per_strategy=2)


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
    print("frozen", verify(folder), "432 trials")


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
                print("block", index, model, i, "/ 108 trials", count, "requests", flush=True)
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
