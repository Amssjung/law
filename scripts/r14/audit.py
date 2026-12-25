"""核对本地报告，并直接用预标原句检查每个回答和两种次序的共同正确数。"""
import argparse
import json
from pathlib import Path

from scripts.r10.collect import unique_pairs
from scripts.r14 import score
from scripts.r14.read import read


def gold():
    by_claim = {}
    raw = Path(__file__).with_name("probes.txt").read_text(encoding="utf-8")
    for line in raw.splitlines()[1:]:
        _, claim, yes, no, weak, other = line.split("|")
        by_claim[claim] = {yes: "支持", no: "反驳", weak: "不足", other: "不足"}
    return by_claim


def check_entry(by_claim, probe, raw):
    expected = {k: by_claim[probe.claim][text] for k, text in zip("AB", probe.texts, strict=True)}
    refs = "".join(k for k in "AB" if expected[k] != "不足")
    label = {"": "不足", "AB": "冲突"}.get(refs, expected.get(refs))
    if (label, refs, expected["A"]) != (probe.label, probe.refs, probe.first_stance):
        raise ValueError("预标与原文不符")
    if raw["method"] == "joint":
        expected = dict(label=label, refs=refs)
    return raw.get("answer") == expected


def audit(folder, data):
    if json.dumps(data, sort_keys=True) != json.dumps(score.report(folder), sort_keys=True):
        raise ValueError("报告与本地输入或评分来源不符")
    samples, _ = read(folder)
    labels = gold()
    errors = set()
    for config, group in samples.items():
        name = "/".join(config)
        correct = set()
        for (key, swap), (probe, _, raw) in group.items():
            if check_entry(labels, probe, raw):
                correct.add((key, swap))
            else:
                errors.add((name, key, swap))
        totals = data["results"][name]["totals"]
        both = sum((key, 1) in correct for key, swap in correct if not swap)
        if (totals["n"], totals["exact"], totals["both"]) != (len(group), len(correct), both):
            raise ValueError("正确数或配对数不符")
        print(name, "exact", len(correct), "both", both)
    recorded = [(row["config"], row["key"], row["swap"]) for row in data["errors"]]
    if len(recorded) != len(errors) or set(recorded) != errors:
        raise ValueError("逐题错例不符")
    print("checked", sum(map(len, samples.values())), "errors", len(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    audit(args.folder, json.loads(args.report.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs))
