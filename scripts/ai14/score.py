"""独立复算 AI-0 工程回归。拒绝不完整或被重复计入的轮次，不读取真实案卷。"""
import hashlib
import json
import statistics
from collections import Counter
from pathlib import Path

from scripts.ai0 import model
from scripts.ai0.questions import CASES
from scripts.ai0.score import GOLD, grade


def verify(rows):
    first, *attempts, final = rows
    if len(CASES) != 30 or len(GOLD) != len(CASES) or first["options"] != model.OPTIONS:
        raise ValueError("题数或生成参数不符")
    for name in ("model.py", "questions.py", "score.py", "local.py"):
        data = Path(model.__file__).with_name(name).read_bytes()
        if hashlib.sha256(data).hexdigest() != first["files"][name]:
            raise ValueError("评分源码与评测版本不符")
    expected = {(case, run) for case in range(1, 31) for run in range(1, 4)}
    failed = []
    problems = Counter()
    groups = {}
    accepted = correct = label_correct = 0
    times = []
    for row in attempts:
        case, run = row["case"], row["run"]
        if type(case) is not int or type(run) is not int or (case, run) not in expected:
            raise ValueError("轮次重复或越界")
        expected.remove((case, run))
        if type(row["valid"]) is not bool:
            raise ValueError("缺少校验结果")
        if "ms" in row:
            times.append(row["ms"])
        result = grade(case - 1, row)
        group = CASES[case - 1][0]
        counts = groups.setdefault(group, Counter())
        counts[result] += 1
        accepted += row["valid"]
        label_correct += row.get("label") == GOLD[case - 1][0]
        if result == "通过":
            correct += 1
        else:
            problems[result] += 1
            failed.append(dict(case=case, run=run, group=group, error=result, accepted=row["valid"]))
    if expected:
        raise ValueError("轮次缺失，禁止缩小分母")
    bad = sorted({row["case"] for row in failed})
    metrics = dict(planned=90, validated_correct=correct, accepted=accepted, accepted_wrong=accepted - correct,
                   errors=problems, groups=groups, failed=bad, perfect=30 - len(bad), timed=len(times),
                   median_ms=statistics.median(times) if times else None,
                   p95_ms=sorted(times)[(95 * len(times) - 1) // 100] if times else None)
    for key, value in metrics.items():
        if final[key] != value:
            raise ValueError("汇总不符 " + key)
    return dict(**metrics, label_correct=label_correct, attempts_failed=failed, model=first["model"],
                scope="已公开工程回归，专业盲测和试点未获确认")


if __name__ == "__main__":
    source = Path("logs/ai/ai-14/model.log")
    result = verify([json.loads(line) for line in source.read_text(encoding="utf-8-sig").splitlines()])
    source.with_name("scores.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for key in ("planned", "label_correct", "validated_correct", "accepted_wrong", "failed", "errors", "p95_ms"):
        print(key, result[key])
