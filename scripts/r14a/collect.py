"""四组离线对照，沿用 R14 的回环地址、权重和枚举契约。"""
import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from scripts.r10 import semantics
from scripts.r14 import collect as runner, experiment as exp
from scripts.r14a.claims import split_claim

EXPECTED = "2ab97111ebfcb6ee1e118bd3d043e5534108d3df6f00ea709e3af292d66e6f7f"
DATA = Path(__file__).with_name("examples.txt")
VARIANTS = (("full", "whole"), ("short", "whole"), ("full", "split"), ("short", "split"))
SOURCES = (*exp.SOURCES, "scripts/r14a/claims.py", "scripts/r14a/collect.py",
           "scripts/r14a/protocol.md", "scripts/r14a/examples.txt")


@dataclass(frozen=True)
class Trial:
    key: str
    family: int
    group: str
    kind: str
    claim: str
    texts: tuple[str, str]
    swap: int


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("预标样本已变化")
    previous = [p for part in exp.trials() for p, _ in part]
    claims = {p.claim for p in previous}
    used = {t for p in previous for t in p.texts}
    counts = Counter()
    halves = [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, yes, no, denied, left, right, other = line.split("|")
        sources = {yes, no, left, right, other}
        if (claim in claims or not split_claim(claim) or denied not in ("1", "2") or len(sources) != 5
                or used.intersection(sources) or not all(line.split("|"))):
            raise ValueError(f"案组 {family} 重复、不完整或不在拆分范围")
        claims.add(claim)
        used.update(sources)
        half = counts[group] % 2
        partial = left if counts[group] < 2 else right
        counts[group] += 1
        pairs = (("支持", yes, other), ("反驳", no, other), ("部分", partial, other),
                 ("冲突", yes, no), ("分散", left, right))
        for i, (kind, a, b) in enumerate(pairs):
            key = exp.digest("|".join((claim, a, b)))[:16]
            for swap in (0, 1):
                texts = (b, a) if (family + i + swap) % 2 else (a, b)
                halves[half].append(Trial(key, family, group, kind, claim, texts, swap))
    if len(counts) != 3 or set(counts.values()) != {4} or len({p.key for h in halves for p in h}) != 60:
        raise ValueError("题量不符")
    return halves


def prompt(claim, texts, length):
    value = semantics.prompt(claim, texts, "plain", "pages")
    if length == "full":
        return value
    if length != "short":
        raise ValueError("未知提示")
    rule = semantics.PAGE_RULE
    short = rule[:rule.index("示例，")] + rule[rule.index("以下为本次任务。"):]
    return short + value.removeprefix(rule)


def plan(half):
    rows = sorted(trials()[half], key=lambda p: exp.digest(p.key + str(p.swap)))
    for i, p in enumerate(rows):
        start = i % 4
        for length, mode in VARIANTS[start:] + VARIANTS[:start]:
            claims = (p.claim,) if mode == "whole" else split_claim(p.claim)
            for j, claim in enumerate(claims):
                text = prompt(claim, p.texts, length)
                fields = dict(key=p.key, swap=p.swap, length=length, mode=mode, part=j, method="pages",
                              prompt_sha256=exp.digest(text))
                yield p, fields, text


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                schema=runner.SCHEMAS["pages"], think=False, planned=1440)


def verify(folder):
    data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(data, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(data, sort_keys=True))


def freeze(folder):
    for half in (0, 1):
        if len(list(plan(half))) != 360:
            raise ValueError("分块不全")
    for model in exp.WEIGHTS:
        runner.require_model(model)
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "planned", 1440, flush=True)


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
                print("block", index, model, i, "/360", flush=True)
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
        for index in range(4):
            run(args.folder, index)
