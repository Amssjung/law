"""整句与独立子项配对采集。整句只是对照，不参与子项建议。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14f import collect as prior, recheck
from scripts.r14g import facts

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "39bbb67bdcae50d49831ed30c5295bd0270c24288cf671133129bc4d4cbc9f46"
SOURCES = (*prior.SOURCES, "scripts/r14g/facts.py", "scripts/r14g/collect.py",
           "scripts/r14g/examples.txt", "scripts/r14g/protocol.md")
ROLES = ("whole", "left", "right")
SIZE = 252


@dataclass(frozen=True)
class Trial:
    family: int
    group: str
    claim: str
    texts: tuple[str, str]
    key: str
    swap: int
    kind: str

    @property
    def identity(self):
        return self.key, self.swap


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("新题摘要变化")
    halves, counts, seen = [[], []], Counter(), set()
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, _, _, full, no, _, left, right, other, ref = line.split("|")
        fields = (claim, full, no, left, right, other, ref)
        if not all(fields) or len(set(fields)) != len(fields) or seen.intersection(fields):
            raise ValueError("案组缺失或重复")
        seen.update(fields)
        half = counts[group] % 2
        counts[group] += 1
        tag = f"【{ref}】"
        different = f"【{ref[:-1]}{(int(ref[-1]) + 1) % 10}】"
        pairs = (("full", full, other), ("partial", left if family % 2 else right, other),
                 ("counter", no, other), ("conflict", full, no), ("same", tag + left, tag + right),
                 ("different", tag + left, different + right), ("missing", left, right))
        for i, (kind, a, b) in enumerate(pairs):
            key = exp.digest("|".join((claim, a, b)))[:16]
            for swap in (0, 1):
                texts = (a, b) if (family + i + swap) % 2 == 0 else (b, a)
                halves[half].append(Trial(family, group, claim, texts, key, swap, kind))
    if len(counts) != 3 or set(counts.values()) != {4} or len({p.identity for h in halves for p in h}) != 168:
        raise ValueError("配对不完整")
    return halves


def task_for(p, model):
    case = f"r14g/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)


def plan(half):
    for i, p in enumerate(sorted(trials()[half], key=lambda p: exp.digest(str(p.identity)))):
        parts = facts.split(p.claim)
        if not parts:
            raise ValueError("预定短句无法安全拆分")
        claims = (p.claim, parts[0].text, parts[1].text)
        for j in range(3):
            slot = (i + j) % 3
            text = panel.prompt("support", claims[slot], p.texts)
            yield p, dict(key=p.key, swap=p.swap, role=ROLES[slot], method="pages",
                          prompt_sha256=exp.digest(text)), text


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
        raise ValueError("题次不完整")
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
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

        write(dict(manifest=seal, block=index, model=model))
        for i, (p, fields, text) in enumerate(plan(half), 1):
            task = task_for(p, model)
            if not recheck.permitted(task, lambda: (task, review.Access(True, True))):
                raise ValueError("冻结的虚构任务未获准")
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("本机权重变化")
            write(dict(**fields, **runner.observe(model, text, "pages")))
            if i % 42 == 0:
                print("block", index, model, i, "/", SIZE, flush=True)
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
