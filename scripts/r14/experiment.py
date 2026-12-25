"""R14 固定样本、八种配置与按案配对次序。"""
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path

from scripts.ai0 import local
from scripts.r1.corpus import Probe, corpus
from scripts.r3.compare import WEIGHTS
from scripts.r10 import cases, collect, semantics

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = "22848603aa06f4113518f0c80d66260c3ef483004337afc1376d18dc55452d12"
SMALL, LARGE = "qwen3:8b", "qwen3:14b"
BLOCKS = ((SMALL, 0), (LARGE, 0), (LARGE, 1), (SMALL, 1))
SOURCES = (*collect.SOURCES, "scripts/r1/collect.py", "scripts/r1/audit.py", "scripts/r10/holdout.txt",
           "scripts/r10/recheck.py", "scripts/r14/experiment.py", "scripts/r14/collect.py",
           "scripts/r14/probes.txt", "scripts/r14/protocol.md")


def digest(text):
    return sha256(text.encode()).hexdigest()


def trials():
    raw = Path(__file__).with_name("probes.txt").read_text(encoding="utf-8").rstrip()
    if digest(raw) != EXPECTED:
        raise ValueError("预标样本摘要变化")
    old = [*corpus().values(), *cases.probes("payment").values(), *cases.probes("holdout").values()]
    claims = {p.claim for p in old}
    used = {text for p in old for text in p.texts}
    counts, keys = Counter(), set()
    result = [[], []]
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, yes, no, weak, other = line.split("|")
        texts = {yes, no, weak, other}
        if (claim in claims or used.intersection(texts) or len(texts) != 4
                or not all(x.strip() for x in line.split("|"))):
            raise ValueError("命题或原文重复、缺失")
        used.update(texts)
        claims.add(claim)
        half = counts[group] % 2
        counts[group] += 1
        for j, (label, a, b) in enumerate((("支持", yes, other), ("反驳", no, other),
                                             ("不足", weak, other), ("冲突", yes, no))):
            key = digest("|".join((claim, a, b)))[:16]
            if key in keys:
                raise ValueError("题号重复")
            keys.add(key)
            for swap in (0, 1):
                reverse = (family + j + swap) % 2
                pair = (b, a) if reverse else (a, b)
                refs = {"不足": "", "冲突": "AB"}.get(label, "AB"[reverse])
                p = Probe(key, family, "r14", group, claim, pair, label, refs)
                result[half].append((cases.question(p, yes), swap))
    if len(counts) != 8 or set(counts.values()) != {4} or len(keys) != 128:
        raise ValueError("案组数不符")
    return result


def plan(half):
    # 确定性打散同题的两种次序。四种输入轮流先发，两个模型逐条对齐。
    items = sorted(trials()[half], key=lambda item: digest(item[0].key + str(item[1])))
    variants = list(product(semantics.METHODS, semantics.MODES))
    for i, (p, swap) in enumerate(items):
        start = i % len(variants)
        for method, mode in variants[start:] + variants[:start]:
            yield p, dict(key=p.key, swap=swap, method=method, mode=mode)


def header():
    files = {name: digest((ROOT / name).read_text(encoding="utf-8")) for name in SOURCES}
    return dict(weights=WEIGHTS, blocks=BLOCKS, options=local.OPTIONS, think=False, planned=2048,
                files=files, schemas=collect.SCHEMAS, sample_every=16)


def requests(half):
    for p, fields in plan(half):
        prompt = semantics.prompt(p.claim, p.texts, fields["mode"], fields["method"])
        yield dict(**fields, prompt_sha256=digest(prompt)), prompt
