"""配对采集。先保存找支持的结果与触发决定，后续两路兼作未触发时的对照。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14d import collect as prior, panel, score as prior_score
from scripts.r14e import routing

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "2c2f6513bdbde5fb603c0650172754167506c9467c44a914e7b30e6e0727fcaa"
SOURCES = (*prior.SOURCES, "scripts/r14d/score.py", "scripts/r14e/examples.txt",
           "scripts/r14e/protocol.md", "scripts/r14e/routing.py", "scripts/r14e/collect.py")
SIZE = 360


@dataclass(frozen=True)
class Trial:
    family: int
    group: str
    claim: str
    texts: tuple[str, str]
    key: str
    swap: int
    repeat: int

    @property
    def identity(self):
        return self.key, self.swap, self.repeat


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("预标样本摘要变化")
    old = [*exp.corpus().values(), *exp.cases.probes("payment").values(), *exp.cases.probes("holdout").values(),
           *(p for suite in (exp, prior.b) for half in suite.trials() for p, _ in half),
           *(p for suite in (prior.a, prior) for half in suite.trials() for p in half)]
    used = {s for p in old for s in (p.claim, *p.texts)}
    for part in prior.c.trials():
        for p in part:
            used.update((*p.claims, *p.texts))
    counts, halves = Counter(), [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, yes, no, weak, other = line.split("|")
        cells = (claim, yes, no, weak, other)
        if not all(cells) or len(set(cells)) != 5 or used.intersection(cells):
            raise ValueError(f"案组 {family} 重复或缺失")
        used.update(cells)
        index = counts[group]
        counts[group] += 1
        for i, (a, b) in enumerate(((yes, other), (no, other), (weak, other), (yes, no))):
            key = exp.digest("|".join((claim, a, b)))[:16]
            for swap in (0, 1):
                texts = (b, a) if (family + i + swap) % 2 else (a, b)
                for repeat in range(2 if i == index else 1):
                    halves[index % 2].append(Trial(family, group, claim, texts, key, swap, repeat))
    if len(counts) != 6 or set(counts.values()) != {4} or len({p.identity for h in halves for p in h}) != 240:
        raise ValueError("案组或复跑不全")
    return halves


def plan(half):
    ordered = sorted(trials()[half], key=lambda p: (p.repeat, exp.digest(str(p.identity))))
    for i, p in enumerate(ordered):
        for role in (("support", "check", "counter") if i % 2 else ("support", "counter", "check")):
            prompt = panel.prompt(role, p.claim, p.texts)
            yield p, dict(key=p.key, swap=p.swap, repeat=p.repeat, method="pages",
                          role=role, prompt_sha256=exp.digest(prompt)), prompt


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
        for i, (p, fields, text) in enumerate(plan(half), 1):
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("模型清单变化")
            row = runner.observe(model, text, "pages")
            if fields["role"] == "support":
                row["decision"] = routing.simulated(routing.task_for(p, model), prior_score.directions(row))
                if row["decision"] == routing.DENIED:
                    raise RuntimeError("核验输入未获准")
            write(dict(**fields, **row))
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
