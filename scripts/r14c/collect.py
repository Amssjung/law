"""冻结虚构案组、三个独立提问和两款本机权重。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14a import collect as split
from scripts.r14b import collect as previous

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "cdac1f25bca67715613447f469d409557b96081e6b32472ed3210e754884d731"
SOURCES = (*previous.SOURCES, "scripts/r14c/examples.txt", "scripts/r14c/protocol.md",
           "scripts/r14c/collect.py", "scripts/r14c/review.py", "scripts/r14c/score.py")
SIZE = 180


@dataclass(frozen=True)
class Trial:
    key: str
    family: int
    group: str
    kind: str
    swap: int
    claims: tuple[str, str, str]
    texts: tuple[str, str]


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("预标样本摘要变化")
    old = [*exp.corpus().values(), *exp.cases.probes("payment").values(), *exp.cases.probes("holdout").values(),
           *(p for suite in (exp, previous) for part in suite.trials() for p, _ in part),
           *(p for part in split.trials() for p in part)]
    used = {s for p in old for s in (p.claim, *p.texts)}
    counts, keys = Counter(), set()
    halves = [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, first, reverse, second, yes, no, other_yes, weak, other_weak, distract = line.split("|")
        cells = line.split("|")[1:]
        if len(set(cells)) != len(cells) or not all(cells) or used.intersection(cells):
            raise ValueError(f"案组 {family} 重复或缺失")
        used.update(cells)
        half = counts[group] % 2
        counts[group] += 1
        for i, (kind, a, b) in enumerate((("部分", yes, other_weak), ("反证", no, other_yes),
                                          ("冲突", yes, no), ("分散", yes, other_yes), ("缺证", weak, distract))):
            key = exp.digest("|".join((first, reverse, second, a, b)))[:16]
            keys.add(key)
            for swap in (0, 1):
                texts = (b, a) if (family + i + swap) % 2 else (a, b)
                halves[half].append(Trial(key, family, group, kind, swap, (first, reverse, second), texts))
    if len(counts) != 3 or set(counts.values()) != {4} or len(keys) != 60:
        raise ValueError("题量不符")
    return halves


def plan(half):
    order = sorted(trials()[half], key=lambda p: exp.digest(p.key + str(p.swap)))
    for i, p in enumerate(order):
        for offset in range(3):
            slot = (i + offset) % 3
            prompt = exp.semantics.prompt(p.claims[slot], p.texts, "plain", "pages")
            yield p, dict(key=p.key, swap=p.swap, slot=slot, method="pages", prompt_sha256=exp.digest(prompt)), prompt


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, planned=SIZE * len(exp.BLOCKS))


def verify(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(meta, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(meta, sort_keys=True))


def freeze(folder):
    if any(len(list(plan(i))) != SIZE for i in (0, 1)):
        raise ValueError("分块不全")
    for model in exp.WEIGHTS:
        runner.require_model(model)
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "planned", SIZE * len(exp.BLOCKS))


def run(folder, index):
    seal = verify(folder)
    model, half = exp.BLOCKS[index]
    runner.require_model(model)
    with (folder / f"block-{index}.jsonl").open("x", encoding="utf-8") as out:
        def write(data):
            print(json.dumps(data, ensure_ascii=False), file=out, flush=True)

        write(dict(manifest=seal, block=index, model=model))
        for i, (_, fields, text) in enumerate(plan(half), 1):
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("模型清单变化")
            write(dict(**fields, **runner.observe(model, text, "pages")))
            if i % 45 == 0:
                print("block", index, model, i, "/", SIZE, flush=True)
        runner.require_model(model)
        verify(folder)
        write({"complete": True})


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
