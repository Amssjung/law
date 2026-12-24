"""R1 固定分母复算及 R2 同输出配对回放。被暂缓的错误不计作答对。"""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from apps.practice import evidence_review as review
from scripts.ai0 import local, model
from scripts.r1.collect import digest, sources
from scripts.r1.corpus import ROUNDS, corpus


def validate(rows, probes):
    header, *attempts, end = rows
    if (header["files"] != sources() or header["options"] != local.OPTIONS or header["name"] != local.MODEL
            or header["think"] is not False or header["rounds"] != ROUNDS
            or not re.fullmatch("[0-9a-f]{64}", header["model"])
            or header["planned"] != ROUNDS * len(probes) or end != {"complete": True}):
        raise ValueError("来源、模型参数或完成标志不符")
    needed = {(key, run) for key in probes for run in range(1, ROUNDS + 1)}
    for row in attempts:
        if not isinstance(row, dict) or not {"key", "run", "valid", "ms"} <= row.keys():
            raise ValueError("尝试记录不完整")
        pair = row["key"], row["run"]
        if type(row["run"]) is not int or pair not in needed:
            raise ValueError("题号或轮次重复或越界")
        needed.remove(pair)
        if (type(row["ms"]) not in (int, float) or not math.isfinite(row["ms"]) or row["ms"] < 0
                or type(row["valid"]) is not bool):
            raise ValueError("计时或检查字段异常")
        if "error" in row:
            if (row["valid"] or set(row) != {"key", "run", "valid", "error", "ms"}
                    or row["error"] not in {"ValueError", "OSError", "TimeoutError", "KeyError", "TypeError",
                                            "ConnectionRefusedError", "ConnectionResetError", "RemoteDisconnected"}):
                raise ValueError("异常记录不完整")
            continue
        label, refs = row["label"], row["refs"]
        if (label not in model.LABELS or refs not in ("", "A", "B", "AB") or type(row["exact"]) is not bool
                or (not refs and not row["exact"])
                or row["valid"] != (row["exact"] and len(refs) == {"不足": 0, "冲突": 2}.get(label, 1))):
            raise ValueError("形式检查与记录不符")
    if needed:
        raise ValueError("缺失题目或轮次")
    return attempts


def gate(claim, texts, label, refs):
    # 不接收类别、标准答案或案组编号。仅对原有检查通过的结论追加核验。
    if label == "不足":
        if any(claim == t.strip("。！ ") for t in texts):
            return review.Review("omitted")
        return review.Review()
    if label == "冲突":
        if not review.counter_record(claim, *texts) or not review.counter_record(claim, *texts[::-1]):
            return review.Review("weak")
        return review.Review()
    cited, other = texts if refs == "A" else texts[::-1]
    finding = review.inspect(claim, cited, cited, refutes=label == "反驳")
    if finding.hold:
        return finding
    if review.counter_record(claim, cited, other):
        return review.Review("conflict")
    return finding


def summarize(items):
    counts = Counter()
    by_key = defaultdict(set)
    missed, blocked, failed = set(), set(), set()
    times = []
    reasons = Counter()
    for probe, row, finding in items:
        times.append(row["ms"])
        key = probe.key
        by_key[key].add((row.get("label"), row.get("refs"), row["valid"], row.get("error")))
        label_ok = row.get("label") == probe.label
        correct = label_ok and row["valid"] and row.get("refs") == probe.refs
        passed = row["valid"] and not finding.hold
        counts["planned"] += 1
        counts["errors"] += "error" in row
        counts["labels_correct"] += label_ok
        counts["complete"] += correct
        counts["after_complete"] += correct and passed
        counts["valid"] += row["valid"]
        counts["accepted_wrong"] += row["valid"] and not correct
        counts["after_wrong"] += passed and not correct
        counts["held_correct"] += correct and finding.hold
        counts["held_wrong"] += finding.hold and not correct
        counts["needs_abstention"] += probe.label == "不足"
        counts["correct_abstention"] += probe.label == "不足" and correct
        counts["false_abstention"] += probe.label != "不足" and row.get("label") == "不足"
        counts["wrong_assertion_before"] += row["valid"] and not correct and row.get("label") != "不足"
        counts["wrong_assertion_passed"] += passed and not correct and row.get("label") != "不足"
        counts["refs_expected"] += len(probe.refs)
        counts["refs_returned"] += len(row.get("refs", ""))
        counts["refs_matched"] += len(set(probe.refs) & set(row.get("refs", ""))) if row.get("exact") else 0
        counts["with_refs"] += bool(row.get("refs"))
        counts["quotes_exact"] += bool(row.get("refs")) and row["exact"]
        counts["supported_answer"] += correct and bool(probe.refs)
        counts["input_tokens"] += row.get("tokens") or 0
        counts["output_tokens"] += row.get("output") or 0
        if finding.code:
            reasons[finding.code] += 1
        if not correct:
            failed.add(key)
        if passed and not correct:
            missed.add(key)
        if correct and finding.hold:
            blocked.add(key)
    return dict(**counts, questions=len(by_key), all_correct=len(by_key) - len(failed),
                stable=sum(len(states) == 1 for states in by_key.values()), reasons=reasons,
                median_ms=round(median(times), 2), p95_ms=sorted(times)[math.ceil(.95 * len(times)) - 1],
                failed=sorted(failed), missed=sorted(missed), blocked=sorted(blocked))


def report(rows):
    probes = corpus()
    buckets = defaultdict(list)
    details = []
    for row in validate(rows, probes):
        probe = probes[row["key"]]
        finding = (gate(probe.claim, probe.texts, row["label"], row["refs"]) if row["valid"]
                   else review.Review())
        for group in ("all", probe.split, probe.group):
            buckets[group].append((probe, row, finding))
        details.append(dict(key=probe.key, family=probe.family, run=row["run"], split=probe.split,
                            group=probe.group, expected=probe.label, wanted=probe.refs,
                            code=finding.code, level=finding.level, held=finding.hold))
    return dict(header=rows[0], scorer=digest(__file__), rules=digest(review.__file__),
                metrics={group: summarize(items) for group, items in buckets.items()}, details=details)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines()]
    result = report(rows)
    result["attempts_sha256"] = digest(args.input)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    for name, stats in result["metrics"].items():
        print(name, {k: v for k, v in stats.items() if not isinstance(v, list) and (name == "all" or k in (
            "planned", "complete", "after_complete", "accepted_wrong", "after_wrong", "held_correct"))})


if __name__ == "__main__":
    main()
