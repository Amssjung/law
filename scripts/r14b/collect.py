"""复用 R14 逐段原文提示与本地采集契约。预标和核验结果不进提示。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14a import collect as previous

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "f54644fc2c8b1753b5cec00b2f67e0e09b9ed72387c9c95127e82b7941444cf0"
SOURCES = (*previous.SOURCES, "scripts/r14/read.py", "scripts/r14/score.py", "scripts/r14a/score.py",
           "scripts/r14b/examples.txt", "scripts/r14b/protocol.md", "scripts/r14b/collect.py",
           "scripts/r14b/events.py", "scripts/r14b/score.py")
SIZE = 96


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("预标样本摘要变化")
    old = [*exp.corpus().values(), *exp.cases.probes("payment").values(), *exp.cases.probes("holdout").values(),
           *(p for half in exp.trials() for p, _ in half), *(p for half in previous.trials() for p in half)]
    claims = {p.claim for p in old}
    used = {t for p in old for t in p.texts}
    counts, keys = Counter(), set()
    halves = [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, yes, no, weak, other = line.split("|")
        texts = {yes, no, weak, other}
        if claim in claims or used.intersection(texts) or len(texts) != 4 or not all(line.split("|")):
            raise ValueError(f"案组 {family} 重复或缺失")
        claims.add(claim)
        used.update(texts)
        half = counts[group] % 2
        counts[group] += 1
        for i, (label, a, b) in enumerate((("支持", yes, other), ("反驳", no, other),
                                          ("不足", weak, other), ("冲突", yes, no))):
            key = exp.digest("|".join((claim, a, b)))[:16]
            keys.add(key)
            for swap in (0, 1):
                reverse = (family + i + swap) % 2
                pair = (b, a) if reverse else (a, b)
                refs = {"不足": "", "冲突": "AB"}.get(label, "AB"[reverse])
                p = exp.Probe(key, family, "r14b", group, claim, pair, label, refs)
                halves[half].append((exp.cases.question(p, yes), swap))
    if len(counts) != 4 or set(counts.values()) != {6} or len(keys) != SIZE:
        raise ValueError("案组不全")
    return halves


def plan(half):
    for p, swap in sorted(trials()[half], key=lambda item: exp.digest(item[0].key + str(item[1]))):
        text = exp.semantics.prompt(p.claim, p.texts, "plain", "pages")
        yield p, dict(key=p.key, swap=swap, method="pages", prompt_sha256=exp.digest(text)), text


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, planned=SIZE * len(exp.BLOCKS))


def verify(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(meta, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("采集或核验来源与清单不符")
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
            if i % 32 == 0:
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
