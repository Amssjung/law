"""一题一对。保留失败分母，分别计算模型判断、原核验和追加核验。"""
import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from scripts.ai0.model import LABELS
from scripts.r1.score import gate
from scripts.r10 import cases, collect, semantics


def merge(a, b):
    # 两段同向时保留全部位置。单条依据的题目会判作多引，不能挑对的一条计分。
    refs = "".join(k for k, v in zip("AB", (a, b)) if v != "不足")
    return ("冲突" if {a, b} == {"支持", "反驳"} else a if a != "不足" else b), refs


def validate(rows, split, method="joint"):
    meta = collect.header(split, method)
    if (len(rows) != meta["planned"] + 2
            or json.dumps(rows[0], sort_keys=True) != json.dumps(meta, sort_keys=True)
            or not isinstance(rows[-1], dict) or set(rows[-1]) != {"complete"} or rows[-1]["complete"] is not True):
        raise ValueError("来源、参数、总数或完成标记不符")
    attempts = []
    for (probe, swap, mode), row in zip(collect.plan(split), rows[1:-1], strict=True):
        if (not isinstance(row, dict) or type(row.get("swap")) is not int
                or (row.get("key"), row["swap"], row.get("mode")) != (probe.key, swap, mode)
                or type(row.get("ms")) not in (float, int) or not math.isfinite(row["ms"]) or row["ms"] < 0):
            raise ValueError("缺漏、重复、次序或计时不符")
        fields = set(row) - {"key", "swap", "mode", "ms"}
        if fields == {"error"} and row["error"] in ("invalid", "connection"):
            attempts.append((probe, row))
        elif (method == "pages" and fields == {"A", "B"}
              and all(row[k] in collect.PAGE_SCHEMA["properties"][k]["enum"] for k in "AB")):
            label, refs = merge(row["A"], row["B"])
            attempts.append((probe, dict(**row, label=label, refs=refs)))
        elif (method == "joint" and fields == {"label", "refs"}
              and row["label"] in LABELS and row["refs"] in ("", "A", "B", "AB")):
            attempts.append((probe, row))
        else:
            raise ValueError("非预期作答字段")
    return attempts


def assess(probe, row):
    label, refs = row.get("label"), row.get("refs", "")
    valid = label is not None and len(refs) == {"冲突": 2, "不足": 0}.get(label, 1)
    common = valid and label == probe.label and refs == probe.refs
    reason = row.get("error", "shape")
    old_hold = True
    if valid:
        old_hold = gate(probe.claim, probe.texts, label, refs).hold
        reason = semantics.hold_reason(probe.claim, probe.texts, label, refs, row.get("A"))
    # 整体任务只有 AB，不知道模型认定哪句为反证。逐段任务额外报告正反颠倒。
    reversed_sides = common and label == "冲突" and "A" in row and row["A"] != probe.first_stance
    exact = common and not reversed_sides
    return dict(n=1, label_ok=label == probe.label, common=common, exact=exact, invalid=not valid,
                reversed_sides=reversed_sides, wrong_insufficient=label == "不足" and probe.label != label,
                old_correct=exact and not old_hold, old_wrong=not exact and not old_hold,
                kept_correct=exact and not reason, held_correct=exact and bool(reason),
                kept_wrong=not exact and not reason, held_wrong=not exact and bool(reason),
                kept_wrong_insufficient=not exact and not reason and label == "不足"), reason


def summarize(attempts):
    groups = defaultdict(Counter)
    reasons = defaultdict(Counter)
    timing = defaultdict(list)
    pairs = defaultdict(dict)
    directions = defaultdict(dict)
    confusion = {mode: defaultdict(Counter) for mode in semantics.MODES}
    for probe, row in attempts:
        mode = row["mode"]
        counts, reason = assess(probe, row)
        groups[mode].update(counts)
        groups[mode + "/" + probe.label].update(counts)
        groups[mode + "/order" + str(row["swap"])].update(counts)
        confusion[mode][probe.label][row.get("label", "失败")] += 1
        if reason:
            reasons[mode][reason] += 1
        timing[mode].append(row["ms"])
        pairs[probe.family, probe.key, row["swap"]][mode] = counts
        if "label" in row:
            refs = row["refs"]
            if row["swap"]:
                refs = {"A": "B", "B": "A"}.get(refs, refs)
            sides = (row["A"], row["B"]) if "A" in row else ()
            directions[mode, probe.key][row["swap"]] = row["label"], refs, sides[::-1] if row["swap"] else sides
    metrics = {}
    for name in ("common", "exact", "kept_correct", "kept_wrong"):
        gains = losses = 0
        families = Counter()
        for (family, _, _), pair in pairs.items():
            change = pair["structured"][name] - pair["plain"][name]
            gains += change > 0
            losses += change < 0
            families[family] += change
        metrics[name] = dict(increased=gains, decreased=losses, unchanged=len(pairs) - gains - losses,
                             families_up=sum(v > 0 for v in families.values()),
                             families_down=sum(v < 0 for v in families.values()), families=len(families))
    for mode, times in timing.items():
        groups[mode]["median_ms"] = round(median(times), 2)
        dual = [d for (m, _), d in directions.items() if m == mode and len(d) == 2]
        groups[mode]["swapped_pairs"] = len(dual)
        groups[mode]["swapped_changed"] = sum(d[0] != d[1] for d in dual)
        groups[mode]["both_orders_correct"] = sum(
            c[mode]["exact"] and pairs[(family, key, 0)][mode]["exact"]
            for (family, key, swap), c in pairs.items() if swap == 1
        )
    return dict(results=dict(sorted(groups.items())), structured_vs_plain=metrics,
                confusion=confusion, hold_reasons=reasons)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=cases.SPLITS)
    parser.add_argument("method", choices=semantics.METHODS)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    raw = [json.loads(line, object_pairs_hook=collect.unique_pairs)
           for line in args.path.read_text(encoding="utf-8").splitlines()]
    print(json.dumps(summarize(validate(raw, args.split, args.method)), ensure_ascii=False, indent=2))
