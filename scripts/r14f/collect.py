"""固定原文、程序、回环权重和两组重读。采集与重放使用同一交接流程。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel, score as previous
from scripts.r14e import collect as prior
from scripts.r14f import recheck

DATA = Path(__file__).parent
SETS = {"examples": (4, "d610a8f4d4349bb577aedf703bf6375673fccc0adf9204ccbe549019bdc6a643"),
        "holdout": (2, "a6c1361752b844fa4578ead5d58b7dc57701c61ebde3285559988b4b74f91972")}
SOURCES = (*prior.SOURCES, "scripts/r14f/examples.txt", "scripts/r14f/holdout.txt",
           "scripts/r14f/protocol.md", "scripts/r14f/checks.py", "scripts/r14f/recheck.py", "scripts/r14f/collect.py")


def trials():
    old = [*exp.corpus().values(), *exp.cases.probes("payment").values(), *exp.cases.probes("holdout").values(),
           *(p for suite in (exp, prior.prior.b) for half in suite.trials() for p, _ in half),
           *(p for suite in (prior.prior.a, prior.prior, prior) for half in suite.trials() for p in half)]
    used = {s for p in old for s in (p.claim, *p.texts)}
    for part in prior.prior.c.trials():
        for p in part:
            used.update((*p.claims, *p.texts))
    family, halves = 0, [[], []]
    for suite, (size, digest) in SETS.items():
        raw = (DATA / (suite + ".txt")).read_text(encoding="utf-8").rstrip()
        if exp.digest(raw) != digest:
            raise ValueError("题集版本变化")
        counts = Counter()
        for line in raw.splitlines()[1:]:
            group, claim, yes, no, weak, other = line.split("|")
            fields = claim, yes, no, weak, other
            family += 1
            if not all(fields) or len(set(fields)) != 5 or used.intersection(fields):
                raise ValueError(f"第 {family} 组重复或缺失")
            used.update(fields)
            half = counts[group] % 2
            counts[group] += 1
            for i, (a, b) in enumerate(((yes, other), (no, other), (weak, other), (yes, no))):
                key = exp.digest("|".join((claim, a, b)))[:16]
                for swap in (0, 1):
                    texts = (a, b) if (family + i + swap) % 2 == 0 else (b, a)
                    halves[half].append((suite, prior.Trial(family, group, claim, texts, key, swap, 0)))
        if len(counts) != 5 or set(counts.values()) != {size}:
            raise ValueError("分层不完整")
    if len({p.identity for part in halves for _, p in part}) != 240:
        raise ValueError("题次标识重复")
    return [sorted(part, key=lambda entry: exp.digest(str(entry[1].identity))) for part in halves]


def task_for(p, model):
    case = f"r14f/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)


def exercise(p, model, observe):
    task = task_for(p, model)

    def ask(role, prompt):
        fields = dict(key=p.key, swap=p.swap, role=role, method="pages", prompt_sha256=exp.digest(prompt))
        return panel.Receipt(task, role, previous.directions(observe(fields, prompt)))

    modes = ("blind", "guided") if p.swap == p.family % 2 else ("guided", "blind")
    result = recheck.execute(task, lambda: (task, review.Access(True, True)), ask, modes)
    if result is None:
        raise ValueError("虚构任务绑定或授权校验失败")
    return result


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, first=480)


def verify(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(meta, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(meta, sort_keys=True))


def freeze(folder):
    if any(len(part) != 120 for part in trials()):
        raise ValueError("题次不完整")
    for model in exp.WEIGHTS:
        runner.require_model(model)
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "first", 480)


def run(folder, index):
    seal = verify(folder)
    model, half = exp.BLOCKS[index]
    runner.require_model(model)
    with (folder / f"block-{index}.jsonl").open("x", encoding="utf-8") as out:
        def write(data):
            print(json.dumps(data, ensure_ascii=False), file=out, flush=True)

        calls = 0

        def observe(fields, prompt):
            nonlocal calls
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("本机权重变化")
            response = runner.observe(model, prompt, "pages")
            write(dict(**fields, **response))
            calls += 1
            return response

        write(dict(manifest=seal, block=index, model=model))
        for i, (_, p) in enumerate(trials()[half], 1):
            exercise(p, model, observe)
            if i % 30 == 0:
                print("block", index, model, i, "/ 120, calls", calls, flush=True)
        runner.require_model(model)
        verify(folder)
        write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("freeze", "all"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.folder)
    else:
        for index in range(len(exp.BLOCKS)):
            run(args.folder, index)
