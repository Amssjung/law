"""同题同次序比较。所有区间保留整组题目和两种次序，失败不从分母中删除。"""
import argparse
import json
import math
import random
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path
from statistics import median, quantiles

from scripts.r10 import recheck, score, semantics
from scripts.r14 import experiment as exp
from scripts.r14.read import read


def assess(probe, answer):
    counts, _ = score.assess(probe, answer)
    label = answer.get("label")
    refs = answer.get("refs", "")
    extra_hold = any(recheck.mismatch(probe.claim, text) for k, text in zip("AB", probe.texts, strict=True)
                     if k in refs)
    one_side = label in ("支持", "反驳")
    risk = (one_side and not counts["exact"]) or counts["reversed_sides"]
    counts.update(
        risk=risk, valid_risk=risk and not counts["invalid"], failures="error" in answer,
        wrong_source=one_side and label == probe.label and refs != probe.refs,
        opposite=one_side and probe.label in ("支持", "反驳") and label != probe.label,
        asserted_on_insufficient=probe.label == "不足" and one_side,
        conflict_to_one=probe.label == "冲突" and one_side,
        false_conflict=probe.label != "冲突" and label == "冲突",
        same_side_extra=one_side and "A" in answer and answer["A"] == answer["B"],
        old_risk=risk and counts["old_wrong"], kept_risk=risk and counts["kept_wrong"],
        extra_correct=counts["kept_correct"] and not extra_hold,
        extra_wrong=counts["kept_wrong"] and not extra_hold,
        extra_risk=risk and counts["kept_wrong"] and not extra_hold,
    )
    return counts


def canonical(answer, swap):
    if "error" in answer:
        return None
    refs = answer["refs"]
    directions = (answer["A"], answer["B"]) if "A" in answer else ()
    if swap:
        refs = {"A": "B", "B": "A"}.get(refs, refs)
        directions = directions[::-1]
    return answer["label"], refs, directions


def describe(group):
    totals, by_group, by_label = Counter(), defaultdict(Counter), defaultdict(Counter)
    directions, rows, stats = {}, [], {}
    for key, (probe, answer, row) in group.items():
        counts = stats[key] = assess(probe, answer)
        totals.update(counts)
        by_group[probe.group].update(counts)
        by_label[probe.label].update(counts)
        totals[f"order_{key[1]}"] += counts["exact"]
        directions[key] = canonical(answer, key[1])
        rows.append(row)
    for key, swap in group:
        if swap:
            a, b = directions[key, 0], directions[key, 1]
            comparable = a is not None and b is not None
            totals["both"] += stats[key, 0]["exact"] and stats[key, 1]["exact"]
            totals["comparable"] += comparable
            totals["changed"] += comparable and a != b
    times = sorted(row["ms"] for row in rows)
    timing = dict(median_ms=round(median(times), 2), p95_ms=times[math.ceil(.95 * len(times)) - 1])
    for field in ("tokens", "output", "load_ms"):
        values = [row[field] for row in rows if field in row]
        timing["median_" + field] = median(values) if values else None
        timing["max_" + field] = max(values, default=None)
    for gate in ("old", "kept", "extra"):
        totals[gate + "_held_correct"] = totals["exact"] - totals[gate + "_correct"]
    return dict(totals=totals, timing=timing, groups=by_group, labels=by_label), stats


def resource_samples(samples):
    result = {}
    for name in exp.WEIGHTS:
        rows = [row["sample"] for config, group in samples.items() if config[0] == name
                for _, _, row in group.values() if "sample" in row]
        result[name] = {}
        for field in ("card_mib", "resident_bytes"):
            values = [r[field] for r in rows if r[field] is not None]
            result[name][field] = dict(n=len(values), minimum=min(values, default=None),
                                       maximum=max(values, default=None), median=median(values) if values else None)
    return result


def resamples(group, count=10000):
    strata = defaultdict(set)
    for probe, _, _ in group.values():
        strata[probe.group].add(probe.family)
    populations = [sorted(strata[k]) for k in sorted(strata)]
    rng = random.Random(14025)
    return [tuple(family for members in populations for family in rng.choices(members, k=len(members)))
            for _ in range(count)]


def difference(group, left, right, metric, draws):
    changes = Counter()
    up = down = 0
    for key, (probe, _, _) in group.items():
        change = right[key][metric] - left[key][metric]
        changes[probe.family] += change
        up += change > 0
        down += change < 0
    scale = 100 / len(group)
    values = [sum(changes[f] for f in draw) * scale for draw in draws]
    cuts = quantiles(values, n=40, method="inclusive")
    return dict(up=up, down=down, cases_up=sum(x > 0 for x in changes.values()),
                cases_down=sum(x < 0 for x in changes.values()), pp=round((up - down) * scale, 2),
                interval=[round(cuts[0], 2), round(cuts[-1], 2)])


def agreement(first, second, left, right):
    shared = wrong = risk = 0
    for key, (p, a, _) in first.items():
        q, b, _ = second[key]
        if p != q:
            raise ValueError("配对样本不符")
        if (not left[key]["invalid"] and not right[key]["invalid"]
                and (a["label"], a["refs"]) == (b["label"], b["refs"])):
            shared += 1
            wrong += not (left[key]["exact"] and right[key]["exact"])
            risk += left[key]["risk"] or right[key]["risk"]
    return dict(shared=shared, wrong=wrong, risk=risk)


def comparisons():
    factors = ((exp.SMALL, exp.LARGE), semantics.METHODS, semantics.MODES)
    for config in product(*factors):
        for axis, (a, b) in enumerate(factors):
            if config[axis] == a:
                other = config[:axis] + (b,) + config[axis + 1:]
                yield config, other, "common" if axis == 1 else "exact"


def report(folder):
    samples, inputs = read(folder)
    summaries, scores, pairs, errors = {}, {}, {}, []
    for config, group in sorted(samples.items()):
        name = "/".join(config)
        summaries[name], scores[config] = describe(group)
        for (key, swap), (p, answer, _) in group.items():
            flags = scores[config][key, swap]
            if not flags["exact"]:
                errors.append(dict(config=name, key=key, swap=swap, family=p.family, expected=p.label,
                                   refs=p.refs, answer=answer, risk=flags["risk"], passed=flags["extra_wrong"]))
    draws = resamples(next(iter(samples.values())))
    for a, b, metric in comparisons():
        left, right = scores[a], scores[b]
        pairs["/".join(a) + " -> " + "/".join(b)] = {
            metric: difference(samples[a], left, right, metric, draws),
            "risk": difference(samples[a], left, right, "risk", draws),
            "agreement": agreement(samples[a], samples[b], left, right),
        }
    sources = {name: exp.digest(Path(__file__).with_name(name).read_text(encoding="utf-8"))
               for name in ("read.py", "score.py")}
    return dict(inputs=inputs, scoring=sources, results=summaries, comparisons=pairs,
                resources=resource_samples(samples), errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    for label, summary in data["results"].items():
        totals = summary["totals"]
        print(label, "exact", totals["exact"], "risk", totals["risk"], "n", totals["n"])
