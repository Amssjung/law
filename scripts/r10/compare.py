"""对齐两种问法，评估同一模型两次判断相符时仍有多少错误。"""
import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.r10 import cases, collect, score, semantics


def read(path, split, method):
    rows = [json.loads(line, object_pairs_hook=collect.unique_pairs)
            for line in path.read_text(encoding="utf-8").splitlines()]
    return score.validate(rows, split, method)


def compare(joint, pages):
    result = {m: Counter() for m in semantics.MODES}
    for (p, first), (q, second) in zip(joint, pages, strict=True):
        if p != q or first["swap"] != second["swap"] or first["mode"] != second["mode"]:
            raise ValueError("两种问法没有按原文和次序配对")
        counts = result[first["mode"]]
        a, _ = score.assess(p, first)
        b, _ = score.assess(p, second)
        counts["n"] += 1
        counts["pages_gained"] += b["common"] and not a["common"]
        counts["pages_lost"] += a["common"] and not b["common"]
        agree = (not a["invalid"] and not b["invalid"] and first["label"] == second["label"]
                 and first["refs"] == second["refs"])
        counts["agreement"] += agree
        # 两次同意也可能共同出错。逐段正反方向纳入核验，不让一致性掩盖颠倒。
        for name in ("old_correct", "old_wrong", "kept_correct", "kept_wrong"):
            counts["agreement_" + name] += agree and b[name]
        counts["agreement_wrong"] += agree and not b["exact"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=cases.SPLITS)
    parser.add_argument("joint", type=Path)
    parser.add_argument("pages", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(read(args.joint, args.split, "joint"), read(args.pages, args.split, "pages")),
                     ensure_ascii=False, indent=2))
