"""三轮独立请求，日志不含原文或模型自由文本。"""
import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from .local import MODEL, OPTIONS, api, generate
from .questions import CASES

LABELS = ["支持", "反驳", "不足", "冲突"]
SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": LABELS},
        "A": {"type": "string"}, "B": {"type": "string"},
    },
    "required": ["label", "A", "B"], "additionalProperties": False,
}
RULE = """仅判定材料能否直接证明所给命题。不推测，注意发言主体、时间、否定。
支持或反驳时在对应字段逐字复制决定性材料的完整原句，未用字段填空串。
正反证据同时存在选冲突并引两句。仅计划、他人转述不能证明本人行为，未知或无关选不足，两字段留空。
"""


def validate(answer, pages):
    label = answer["label"]
    if label not in LABELS or set(answer) != {"label", "A", "B"}:
        raise ValueError
    refs = "".join(k for k in "AB" if answer[k])
    valid = all(answer[k] == pages.get(k) for k in refs)
    valid &= len(refs) == {"不足": 0, "冲突": 2}.get(label, 1)
    return dict(label=label, refs=refs, valid=valid)


def ask(case):
    _, claim, *texts = case
    pages = dict(zip("AB", texts))
    try:
        answer, stats = generate(RULE + json.dumps([claim, pages], ensure_ascii=False), SCHEMA)
        return {**stats, **validate(answer, pages)}
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return {"error": type(exc).__name__, "valid": False}


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def main():
    files = Path(__file__).parent
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(files.glob("*.py"))}
    digest = next(m["digest"] for m in api("tags")["models"] if m["name"] == MODEL)
    emit(files=hashes, options=OPTIONS, model=digest)
    rows = []
    for n in range(3):
        for i, case in enumerate(CASES):
            row = ask(case)
            rows.append((i, row))
            emit(run=n + 1, case=i + 1, **row)
    from .score import GOLD, grade

    if len(GOLD) != len(CASES):
        raise ValueError("mismatched cases")
    errors = Counter()
    groups = defaultdict(Counter)
    bad = set()
    passed = raw = accepted = 0
    times = []
    for i, row in rows:
        result = grade(i, row)
        groups[CASES[i][0]][result] += 1
        raw += result == "通过"
        accepted += row["valid"]
        passed += result == "通过" and row["valid"]
        if result != "通过":
            bad.add(i + 1)
            errors[result] += 1
        if "ms" in row:
            times.append(row["ms"])
    emit(planned=len(rows), raw_correct=raw, validated_correct=passed, accepted=accepted,
         accepted_wrong=accepted - passed, perfect=len(CASES) - len(bad), failed=sorted(bad),
         errors=errors, groups=groups, timed=len(times), total_ms=round(sum(times)),
         median_ms=statistics.median(times) if times else None,
         p95_ms=sorted(times)[math.ceil(.95 * len(times)) - 1] if times else None)


if __name__ == "__main__":
    main()
