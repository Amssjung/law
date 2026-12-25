"""冻结同题三种问法。每次生成只发送本题的原始命题、A、B 和固定角色指令。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14a import collect as a
from scripts.r14b import collect as b
from scripts.r14c import collect as c
from scripts.r14d import panel

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "c919a5abb9422497221b5452e42f0281da714a59797deb4f8d775080f0895258"
SOURCES = (*c.SOURCES, "scripts/r14d/collect.py", "scripts/r14d/panel.py",
           "scripts/r14d/examples.txt", "scripts/r14d/protocol.md")
SIZE = 420


@dataclass(frozen=True)
class Trial:
    suite: str
    key: str
    family: int
    group: str
    swap: int
    slot: int
    claim: str
    texts: tuple[str, str]

    @property
    def identity(self):
        return self.suite, self.key, self.swap, self.slot


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("预标题变化")
    old = [*exp.corpus().values(), *exp.cases.probes("payment").values(), *exp.cases.probes("holdout").values(),
           *(p for suite in (exp, b) for part in suite.trials() for p, _ in part), *(p for h in a.trials() for p in h)]
    used = {s for p in old for s in (p.claim, *p.texts)}
    counts = Counter()
    halves = [[], []]
    for part in c.trials():
        for p in part:
            used.update((*p.claims, *p.texts))
            if p.family in (5, 12):
                for slot in (0, 1):
                    halves[int(p.family == 12)].append(Trial("r14c", p.key, p.family, p.group, p.swap,
                                                           slot, p.claims[slot], p.texts))
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, first, second, pos, neg, other_pos, other_neg, weak, other_weak = line.split("|")
        cells = line.split("|")[1:]
        if len(set(cells)) != len(cells) or not all(cells) or used.intersection(cells):
            raise ValueError(f"案组 {family} 重复或缺失")
        used.update(cells)
        half = counts[group] % 2
        counts[group] += 1
        pairs = ((pos, other_neg), (neg, other_pos), (pos, neg), (other_pos, other_neg), (weak, other_weak))
        for i, (left, right) in enumerate(pairs):
            key = exp.digest("|".join((first, second, left, right)))[:16]
            for swap in (0, 1):
                texts = (right, left) if (family + i + swap) % 2 else (left, right)
                for slot, claim in enumerate((first, second)):
                    halves[half].append(Trial("new", key, family, group, swap, slot, claim, texts))
    if (len(counts) != 3 or set(counts.values()) != {4}
            or len({p.identity for half in halves for p in half}) != 280):
        raise ValueError("案组或配对缺失")
    return halves


def plan(half):
    rows = sorted(trials()[half], key=lambda t: exp.digest(str(t.identity)))
    for i, p in enumerate(rows):
        start = i % len(panel.ROLES)
        for role in panel.ROLES[start:] + panel.ROLES[:start]:
            text = panel.prompt(role, p.claim, p.texts)
            fields = dict(suite=p.suite, key=p.key, slot=p.slot, swap=p.swap, role=role,
                          method="pages", prompt_sha256=exp.digest(text))
            yield p, fields, text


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
            if i % 60 == 0:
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
