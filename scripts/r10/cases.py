"""R1 开发集、双边付款压力题及独立冻结的合成复验题。"""
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from scripts.r1.corpus import Probe, corpus

DATA = Path(__file__).with_name("holdout.txt")
EXPECTED = "38ebecc7391d609a08ad8b7bb13da986daa18930b3a8921fed6358aaec2d0f29"
SPLITS = ("dev", "payment", "holdout")


@dataclass(frozen=True)
class Question(Probe):
    first_stance: str


def question(p, positive):
    # 冲突题也必须核对正反方向。预标来自同组的支持题，不能进抽取器或提示。
    if p.label == "冲突":
        if positive not in p.texts:
            raise ValueError("冲突题缺少同组正面材料")
        first = "支持" if p.texts[0] == positive else "反驳"
    else:
        first = p.label if p.refs == "A" else "不足"
    return Question(**vars(p), first_stance=first)


def payments():
    # 相同两方的不同目标不得共用上一题的方向。干扰项始终是另一用途或另一方向。
    a, b = "虚构山川公司", "虚构林海商行"
    for n, (purpose, value, equivalent) in enumerate((
        ("本金", "壹万元整", "10000元"), ("利息", "350元", "350.00元"),
        ("尾款", "人民币8,000元", "8000元"), ("租金", "1200美元", "1200美元"),
        ("货款", "2万元", "20000元"), ("服务费", "800欧元", "800欧元"),
    )):
        for payer, recipient in ((a, b), (b, a)):
            target = f"向{recipient}支付{purpose}"
            reverse = f"{recipient}已向{payer}支付{purpose}{equivalent}。"
            different = f"{payer}已向{recipient}支付违约金{equivalent}。"
            uncertain = f"{payer}{('应当', '拟', '应')[n % 3]}{target}{equivalent}。"
            yield ("付款", f"{payer}已{target}{value}", f"{payer}向{recipient}已支付{purpose}{equivalent}。",
                   f"{payer}尚未{target}{equivalent}。", uncertain, reverse if n % 2 else different)


def probes(split):
    old = corpus()
    if split == "dev":
        positive = {p.family: p.texts["AB".index(p.refs)] for p in old.values() if p.label == "支持"}
        return {k: question(p, positive[p.family]) for k, p in old.items() if p.split == "dev"}
    if split == "holdout":
        raw = DATA.read_text(encoding="utf-8").rstrip()
        if sha256(raw.encode()).hexdigest() != EXPECTED:
            raise ValueError("复验材料摘要变化")
        families = (line.split("|") for line in raw.splitlines() if not line.startswith("#"))
    elif split == "payment":
        families = payments()
    else:
        raise ValueError("未知题集")
    result = {}
    claims = {p.claim for p in old.values()}
    for i, (group, claim, yes, no, weak, other) in enumerate(families, 1):
        if (not all((group, claim, yes, no, weak, other)) or claim in claims
                or len({yes, no, weak, other}) != 4):
            raise ValueError("案组重复或材料异常")
        claims.add(claim)
        for j, (label, first, second) in enumerate((
            ("支持", yes, other), ("反驳", no, other), ("不足", weak, other), ("冲突", yes, no),
        )):
            reverse = (i + j) % 2
            texts = (second, first) if reverse else (first, second)
            refs = {"不足": "", "冲突": "AB"}.get(label, "AB"[reverse])
            key = sha256("|".join((claim, *texts)).encode()).hexdigest()[:16]
            result[key] = question(Probe(key, i, split, group, claim, texts, label, refs), yes)
    if len(result) != {"holdout": 80, "payment": 48}[split]:
        raise ValueError("样本数或题号异常")
    return result


def trials(split):
    items = probes(split)
    for i, key in enumerate(sorted(items)):
        probe = items[key]
        for swap in range(1 if split == "dev" else 2):
            if swap:
                refs = {"A": "B", "B": "A"}.get(probe.refs, probe.refs)
                if probe.label == "冲突":
                    first = "反驳" if probe.first_stance == "支持" else "支持"
                else:
                    first = probe.label if refs == "A" else "不足"
                probe = replace(probe, texts=probe.texts[::-1], refs=refs, first_stance=first)
            yield probe, swap, (i + swap) % 2
