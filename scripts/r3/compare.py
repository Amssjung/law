"""R3 配对复算，拒绝缺题、换权重、换参数和改动冻结基准。"""
import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from apps.practice import evidence_review
from scripts.ai0 import local, model
from scripts.r1 import audit, score
from scripts.r1.collect import digest, sources
from scripts.r1.corpus import ROUNDS, corpus
from scripts.r3 import bench

BASELINE = "593b6336d98e19a89b7e8276a2c852f274309140f877f7a1e54c9b41244d3a92"

WEIGHTS = {
    "qwen3:8b": "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41",
    "qwen3:14b": "bdbd181c33f2ed1b31c972991882db3cf4d192569092138a7d29e973cd9debe8",
}


def validate(rows, name, mode, probes):
    head, *attempts, end = rows
    if (mode not in bench.FORMATS or head["mode"] != mode or head["name"] != name
            or head["model"] != WEIGHTS[name]
            or head["runner"] != digest(bench.__file__) or head["files"] != sources()
            or head["options"] != local.OPTIONS or head["think"] is not False
            or head["rounds"] != ROUNDS or head["planned"] != ROUNDS * len(probes)
            or len(attempts) != head["planned"] or end != {"complete": True} or end["complete"] is not True):
        raise ValueError("版本、参数、分母或尾标不符")
    order = [(run, key) for run in range(1, ROUNDS + 1) for key in sorted(probes)]
    for row, pair in zip(attempts, order, strict=True):
        if (type(row["run"]) is not int or (row["run"], row["key"]) != pair
                or type(row["valid"]) is not bool or type(row["ms"]) not in (float, int)
                or not math.isfinite(row["ms"]) or row["ms"] < 0):
            raise ValueError("轮次、题序或计时异常")
        if "error" in row:
            if (row["valid"] or row["error"] not in ("OSError", "ValueError")
                    or set(row) != {"key", "run", "valid", "ms", "error"}):
                raise ValueError("异常记录不符")
            continue
        label, refs, exact = row["label"], row["refs"], row["exact"]
        if (set(row) != {"key", "run", "valid", "ms", "label", "refs", "exact", "tokens", "output", "load_ms"}
                or label not in model.LABELS or refs not in ("", "A", "B", "AB")
                or type(exact) is not bool or (not exact and (not refs or mode == "position"))
                or row["valid"] != (exact and len(refs) == {"不足": 0, "冲突": 2}.get(label, 1))
                or any(type(row[k]) is not int or row[k] < 0 for k in ("tokens", "output"))
                or type(row["load_ms"]) not in (float, int) or not math.isfinite(row["load_ms"])
                or row["load_ms"] < 0):
            raise ValueError("引文、结构或计数异常")
    return attempts


def metrics(attempts, probes, mode):
    groups = defaultdict(list)
    pairs = {}
    for row in attempts:
        probe = probes[row["key"]]
        finding = (score.gate(probe.claim, probe.texts, row["label"], row["refs"])
                   if row["valid"] else evidence_review.Review())
        for key in ("all", probe.split, "group/" + probe.group, "label/" + probe.label):
            groups[key].append((probe, row, finding))
        correct = row["valid"] and row["label"] == probe.label and row["refs"] == probe.refs
        kept = row["valid"] and not finding.hold
        pairs[row["run"], probe.key] = dict(complete=correct, after_complete=correct and kept,
                                            after_wrong=not correct and kept,
                                            wrong_assertion_passed=not correct and kept and row["label"] != "不足")
    results = {k: score.summarize(items) for k, items in groups.items()}
    if mode == "position":
        for group in results.values():
            group["program_filled"] = group.pop("quotes_exact")
    return results, pairs


def paired(before, after):
    if before.keys() != after.keys():
        raise ValueError("配对题目不一致")
    changes = {}
    for metric in next(iter(before.values())):
        counts = Counter()
        for key, old in before.items():
            diff = int(after[key][metric]) - int(old[metric])
            counts[{-1: "removed", 0: "unchanged", 1: "added"}[diff]] += 1
        changes[metric] = dict(counts)
    return changes


def compare(baseline, directory, sizes):
    path = baseline / "attempts.jsonl"
    if digest(path) != BASELINE:
        raise ValueError("R1 记录不符")
    original = audit.audit(path, baseline / "results-final.json")
    probes = corpus()
    pairs = {"r1": metrics(audit.load_rows(path)[1:-1], probes, "quote")[1]}
    experiments = {}
    comparisons = [("r1", "8b-quote")]
    for size in sizes:
        name = "qwen3:" + size
        expected = original if size == "8b" else None
        for mode in bench.FORMATS:
            key = size + "-" + mode
            path = directory / (key + ".jsonl")
            rows = audit.load_rows(path)
            attempts = validate(rows, name, mode, probes)
            if expected and rows[0]["model"] != expected:
                raise ValueError("同模型两组权重不同")
            expected = rows[0]["model"]
            stats, pairs[key] = metrics(attempts, probes, mode)
            experiments[key] = dict(header=rows[0], sha256=digest(path), metrics=stats)
            if size != "8b":
                comparisons.append(("8b-" + mode, key))
        comparisons.append((size + "-quote", size + "-position"))
    return dict(baseline=BASELINE, scorer=digest(score.__file__), review=digest(evidence_review.__file__),
                comparison=digest(__file__), experiments=experiments,
                pairs={a + " to " + b: paired(pairs[a], pairs[b]) for a, b in comparisons})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--control-only", action="store_true")
    args = parser.parse_args()
    result = compare(args.baseline, args.directory, ("8b",) if args.control_only else ("8b", "14b"))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    for name, exp in result["experiments"].items():
        print(name, {k: v for k, v in exp["metrics"]["all"].items() if not isinstance(v, list)})
