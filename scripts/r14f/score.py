"""按段验证方向与纠错，按整案配对比较。开发题、留出题和旧题分列。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14b import events
from scripts.r14c import review
from scripts.r14e import score as old
from scripts.r14f import checks, collect

MODES = ("first", "blind", "guided")


def replay(p, model, stream):
    rows = {}

    def observe(fields, prompt):
        row = next(stream, None)
        read.validate(row, fields, False)
        rows[fields["role"]] = row
        return row

    return collect.exercise(p, model, observe), rows


def inputs(folder):
    seal = collect.verify(folder)
    paths = [folder / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("分块不全或重复")
    groups, hashes = defaultdict(dict), {}
    plans = collect.trials()
    for i, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[i]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(s, object_pairs_hook=collect.runner.unique_pairs) for s in raw.decode().splitlines()]
        header = dict(manifest=seal, block=i, model=model)
        if (len(rows) < 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("分块标记或版本不符")
        stream = iter(rows[1:-1])
        for suite, p in plans[half]:
            group = groups[model, suite]
            if p.identity in group:
                raise ValueError("重复任务")
            group[p.identity] = p, *replay(p, model, stream)
        if list(stream):
            raise ValueError("多余回答")
    return groups, hashes


def gold(suite):
    marks = {}
    for line in (collect.DATA / (suite + ".txt")).read_text(encoding="utf-8").splitlines()[1:]:
        _, _, yes, no, weak, other = line.split("|")
        marks[yes], marks[no] = "支持", "反驳"
        marks[weak] = marks[other] = "不足"
    return marks


def evaluate(result, mode, truth):
    prediction = result.proposal(mode)
    reply = dict(result.replies).get(mode)
    counts = Counter(n=1, calls=1 + int(bool(result.disputed) and mode != "first"),
                     failed=int(prediction is None), exact=int(prediction == truth))
    for i, expected in enumerate(truth):
        guess = prediction[i] if prediction else None
        first = result.first[i] if result.first else None
        rule = result.rules[i][0]
        flagged = i in result.disputed
        agreed = rule is not None and guess == rule
        # 初判、程序和本方案复核的反证都保留。对照组的回答不得流入本组。
        alert = "反驳" in (first, rule, reply[i] if reply else None)
        counts.update(miss=expected == "反驳" and guess != "反驳",
                      false=expected != "反驳" and guess == "反驳",
                      reverse_support=expected == "反驳" and guess == "支持",
                      weak_support=expected == "不足" and guess == "支持",
                      alert_miss=expected == "反驳" and not alert,
                      alert_false=expected != "反驳" and alert,
                      accepted=flagged and agreed, accepted_right=flagged and agreed and guess == expected,
                      open=flagged and not agreed, wrong_agreement=agreed and guess != expected,
                      corrected=first != expected and guess == expected,
                      spoiled=first == expected and guess != expected,
                      protected=bool(reply and not flagged and reply[i] != first),
                      protected_right=bool(reply and not flagged and reply[i] != first and first == expected))
    return counts


def qualifies(totals):
    chosen = totals["guided"]
    return all(chosen["exact"] > base["exact"] and chosen["miss"] <= base["miss"]
               and chosen["false"] <= base["false"] and chosen["wrong_agreement"] <= base["wrong_agreement"]
               for base in (totals["first"], totals["blind"])) and chosen["accepted"] == chosen["accepted_right"]


def summarize(group, suite):
    marks = gold(suite)
    totals, flags = {n: Counter() for n in MODES}, {n: {} for n in MODES}
    timing, categories = defaultdict(list), defaultdict(Counter)
    coverage, details = Counter(), []
    for key, (p, result, rows) in group.items():
        truth = tuple(marks[t] for t in p.texts)
        stats = Counter(trials=1, triggered=int(bool(result.disputed)), disputed=len(result.disputed))
        for i, (rule, _) in enumerate(result.rules):
            stats.update(positions=1, covered=rule is not None, wrong=rule is not None and rule != truth[i],
                         uncovered_error=rule is None and result.first is not None and result.first[i] != truth[i])
        coverage.update(stats)
        categories[p.group].update(stats)
        views = {}
        for mode in MODES:
            counts = evaluate(result, mode, truth)
            flags[mode][key] = counts
            totals[mode].update(counts)
            categories[p.group][mode] += counts["exact"]
            timing[mode].append(sum(row["ms"] for role, row in rows.items() if role in ("first", mode)))
            views[mode] = dict(prediction=result.proposal(mode), states=list(result.states(mode)), counts=counts)
        details.append(dict(key=p.key, family=p.family, group=p.group, swap=p.swap, truth=truth,
                            review=asdict(result), views=views))
    for key, (p, a, _) in group.items():
        if p.swap:
            continue
        b = group[p.key, 1, 0][1]
        for mode in MODES:
            x, y = a.proposal(mode), b.proposal(mode)
            if x is not None and y is not None:
                totals[mode].update(pairs=1, changed=x != y[::-1])
    draws = paired.resamples(group)
    changes = {f"{b}_vs_{a}": paired.difference(group, flags[a], flags[b], "exact", draws)
               for a, b in (("blind", "guided"), ("first", "guided"), ("first", "blind"))}
    return dict(coverage=coverage, totals=totals, categories=categories, qualifies=qualifies(totals),
                median_ms={k: round(median(v), 2) for k, v in timing.items()}, changes=changes, details=details)


def historical():
    """旧样本按唯一命题和原文去重，不复用其作答或触发模型。"""
    marks = old.gold()
    seen, counts = set(), defaultdict(Counter)
    for half in collect.prior.trials():
        for p in half:
            for t in p.texts:
                if (p.claim, t) in seen:
                    continue
                seen.add((p.claim, t))
                target, _ = events.extract(review.normalize(p.claim))
                before = review.compare(None if review.LIMIT.search(p.claim) else target, t)[0]
                after = checks.compare(p.claim, t)[0]
                counts[p.group].update(n=1, before=before is not None, after=after is not None,
                                       old_wrong=before is not None and before != marks[t],
                                       wrong=after is not None and after != marks[t])
    return counts


def report(folder):
    groups, hashes = inputs(folder)
    models = {m: {s: summarize(groups[m, s], s) for s in collect.SETS} for m in collect.exp.WEIGHTS}
    return dict(manifest=collect.verify(folder), hashes=hashes, historical=historical(), models=models,
                expand=all(s["holdout"]["qualifies"] for s in models.values()),
                scorer=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, suites in result["models"].items():
        for suite, summary in suites.items():
            print(model, suite, json.dumps({k: v for k, v in summary.items() if k != "details"}, ensure_ascii=False))
    print("historical", result["historical"], "expand", result["expand"])
