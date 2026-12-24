"""公开工程样本。答案只供评分，开发和回归按整组划分。"""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

DATA = Path(__file__).with_name("cases.txt")
ROUNDS = 3


@dataclass(frozen=True)
class Probe:
    key: str
    family: int
    split: str
    group: str
    claim: str
    texts: tuple[str, str]
    label: str
    refs: str


def corpus():
    result = {}
    groups = {}
    claims = set()
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        group, claim, yes, no, unsure, other = line.split("|")
        if claim in claims or not all(line.split("|")) or len({yes, no, unsure, other}) != 4:
            raise ValueError("重复案组或材料缺失")
        claims.add(claim)
        family = len(claims)
        groups[group] = groups.get(group, 0) + 1
        split = "dev" if groups[group] <= 3 else "regression"
        for variant, (label, first, second) in enumerate((
            ("支持", yes, other), ("反驳", no, other), ("不足", unsure, other), ("冲突", yes, no),
        )):
            reverse = (family + variant) % 2
            texts = (second, first) if reverse else (first, second)
            refs = {"不足": "", "冲突": "AB"}.get(label, "AB"[reverse])
            key = sha256((claim + "|" + "|".join(texts)).encode()).hexdigest()[:12]
            if key in result:
                raise ValueError("题号碰撞")
            result[key] = Probe(key, family, split, group, claim, texts, label, refs)
    if len(groups) != 12 or set(groups.values()) != {5} or len(result) != 240:
        raise ValueError("工程题必须覆盖十二类六十组二百四十题")
    return result
