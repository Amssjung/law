"""检查逐题记录和报告一致性。旧题使用原评分先复算，两个分母不合并。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.ai0.questions import CASES
from scripts.ai0.score import grade
from scripts.ai14.score import verify
from scripts.r1.collect import digest
from scripts.r1.score import gate, report


def load_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()]


def audit(attempts, result):
    rows = load_rows(attempts)
    computed = report(rows)
    computed["attempts_sha256"] = digest(attempts)
    if computed != json.loads(result.read_text(encoding="utf-8")):
        raise ValueError("输入、规则或报告不一致")
    mistakes = Counter()
    for obs, item in zip(rows[1:-1], computed["details"], strict=True):
        if not obs["valid"]:
            continue
        if (obs["label"], obs["refs"]) != (item["expected"], item["wanted"]):
            mistakes["暂缓" if item["held"] else "仍放过", obs["label"]] += 1
    totals = computed["metrics"]["all"]
    if (sum(mistakes.values()) != totals["accepted_wrong"]
            or sum(n for (key, _), n in mistakes.items() if key == "仍放过") != totals["after_wrong"]
            or totals["complete"] != totals["after_complete"] + totals["held_correct"]):
        raise ValueError("成对计数不符")
    print("R1", computed["attempts_sha256"], totals["planned"], sorted(mistakes.items()))
    return rows[0]["model"]


def replay_legacy(path, model):
    rows = load_rows(path)
    original = verify(rows)
    if original["model"] != model:
        raise ValueError("两批权重摘要不一致")
    tally = Counter()
    for row in rows[1:-1]:
        if not row["valid"]:
            continue
        i = row["case"] - 1
        _, claim, *texts = CASES[i]
        if len(texts) == 1:
            texts.append("")
        finding = gate(claim, tuple(texts), row["label"], row["refs"])
        outcome = "正确" if grade(i, row) == "通过" else "错误"
        tally["暂缓" if finding.hold else "保留", outcome] += 1
    print("AI-0", digest(path), original["planned"], sorted(tally.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("attempts", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--legacy", type=Path)
    args = parser.parse_args()
    model_id = audit(args.attempts, args.result)
    if args.legacy:
        replay_legacy(args.legacy, model_id)
