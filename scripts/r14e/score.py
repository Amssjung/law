"""配对复算单次、按需和全量方案。复跑单列，选中角色以外的结果不参与方案判断。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from math import ceil
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14c import review
from scripts.r14d import panel, score as prior
from scripts.r14e import collect, routing

POLICIES = ("original", "optimized", "adaptive", "full")


def inputs(folder):
    seal = collect.verify(folder)
    groups, hashes = defaultdict(dict), {}
    paths = [folder / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("分块不全或重复")
    for index, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(s, object_pairs_hook=collect.runner.unique_pairs) for s in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(rows) != collect.SIZE + 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("分块版本、条数或标记不符")
        for (p, fields, _), row in zip(collect.plan(half), rows[1:-1], strict=True):
            trial, answers = groups[model].setdefault(p.identity, (p, {}))
            if (trial != p or not isinstance(row, dict) or type(row.get("repeat")) is not int
                    or fields["role"] in answers):
                raise ValueError("重复或错误的角色记录")
            payload = row.copy()
            if fields["role"] == "support":
                decision = payload.pop("decision", None)
            read.validate(payload, fields, False)
            if fields["role"] == "support":
                task = routing.task_for(p, model)
                if decision == routing.DENIED or decision != routing.simulated(task, prior.directions(row)):
                    raise ValueError("首路触发决定不符")
            answers[fields["role"]] = row
    expected = {p.identity for half in collect.trials() for p in half}
    if (set(groups) != set(collect.exp.WEIGHTS) or any(set(g) != expected for g in groups.values())
            or any(set(a) != set(panel.ROLES) for g in groups.values() for _, a in g.values())):
        raise ValueError("模型、案组或角色不全")
    return groups, hashes


def gold():
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, _, yes, no, weak, other = line.split("|")
        marks[yes], marks[no] = "支持", "反驳"
        marks[weak] = marks[other] = "不足"
    return marks


def assess(task, rows, roles, truth):
    used = [rows[r] for r in roles]
    answers = [panel.Receipt(task, r, prior.directions(rows[r])) for r in roles]
    failed = any(a.directions is None for a in answers)
    primary, signals = set(), set()
    counts = Counter(n=1, calls=len(used), failed=int(failed), counter_pages=truth.count("反驳"))
    if len(roles) == 1:
        prediction = answers[0].directions
        report = review.assess(review.Reading(task.frame, task.claim, prediction))
        for i, item in enumerate(report.evidence):
            if item.checked == "反驳" or (item.checked is None and item.reported == "反驳"):
                primary.add(i)
            if item.counter_signal:
                signals.add(i)
    else:
        report = panel.compare(task, answers, lambda: (task, review.Access(True, True)))
        if bool(report.findings) == failed:
            raise ValueError("三路交卷状态异常")
        prediction = None if failed else tuple(prior.majority(f.votes) for f in report.findings)
        for i, f in enumerate(report.findings):
            if f.alert == "优先核对反证":
                primary.add(i)
            if f.alert:
                signals.add(i)
            counts.update(shared_wrong=len(set(f.votes)) == 1 and prediction[i] != truth[i],
                          minority_correct=prediction[i] not in (None, truth[i]) and truth[i] in f.votes)
    counts.update(exact=prediction == truth, tie=not failed and None in prediction)
    for i, expected in enumerate(truth):
        predicted = prediction[i] if prediction else None
        negative = expected == "反驳"
        counts.update(weak_support=expected == "不足" and predicted == "支持",
                      reverse_support=negative and predicted == "支持",
                      false_counter=not negative and predicted == "反驳")
        for name, alerts in (("priority", primary), ("all", signals)):
            counts[name + "_hit"] += negative and i in alerts
            counts[name + "_miss"] += negative and i not in alerts
            counts[name + "_false"] += not negative and i in alerts
    return dict(prediction=prediction, counts=counts, report=asdict(report),
                ms=round(sum(r["ms"] for r in used), 3),
                tokens=None if failed else sum(r["tokens"] for r in used))


def evaluate(p, rows, model, marks):
    task = routing.task_for(p, model)
    truth = tuple(marks[t] for t in p.texts)
    reason = rows["support"]["decision"]
    selected = routing.roles(reason)
    single = assess(task, rows, ("support",), truth)
    full = assess(task, rows, panel.ROLES, truth)
    policies = dict(original=assess(task, rows, ("check",), truth), optimized=single,
                    adaptive=single if len(selected) == 1 else full, full=full)
    return dict(trial=asdict(p), reason=reason, triggered=len(selected) == 3, truth=truth, policies=policies)


def stability(data, repeat):
    result = Counter()
    for (key, swap, rerun), item in data.items():
        if rerun != repeat or (not repeat and swap):
            continue
        other = data[key, swap if repeat else 1, 0]
        result.update(pairs=1, route_changed=item["triggered"] != other["triggered"])
        for name in POLICIES:
            left = item["policies"][name]["prediction"]
            right = other["policies"][name]["prediction"]
            if left is not None and right is not None:
                result[name + "_pairs"] += 1
                result[name + "_changed"] += left != (right if repeat else right[::-1])
    return result


def qualifies(totals):
    """采集前约定的优先复验门槛，只在各方案使用同一组主测题次时比较。"""
    baseline, candidate = totals["optimized"], totals["adaptive"]
    return (candidate["exact"] > baseline["exact"]
            and candidate["priority_miss"] <= baseline["priority_miss"]
            and candidate["priority_false"] <= baseline["priority_false"]
            and candidate["calls"] < totals["full"]["calls"])


def summarize(group, model, marks):
    data = {k: evaluate(p, rows, model, marks) for k, (p, rows) in group.items()}
    samples = {k: (p, None, None) for k, (p, _) in group.items() if not p.repeat}
    draws = paired.resamples(samples)
    totals, categories, costs, flags = {}, defaultdict(dict), {}, {}
    for name in POLICIES:
        main = {k: data[k]["policies"][name] for k in samples}
        flags[name] = {k: item["counts"] for k, item in main.items()}
        totals[name] = Counter()
        for k, counts in flags[name].items():
            totals[name].update(counts)
            categories[samples[k][0].group].setdefault(name, Counter()).update(counts)
        costs[name] = {}
        for field in ("ms", "tokens"):
            values = sorted(v[field] for v in main.values() if v[field] is not None)
            if values:
                costs[name][field] = dict(n=len(values), total=round(sum(values), 2),
                                          median=round(median(values), 2), p95=values[ceil(.95 * len(values)) - 1])
    changes = {f"{right}_vs_{left}": paired.difference(samples, flags[left], flags[right], "exact", draws)
               for left, right in (("original", "optimized"), ("optimized", "adaptive"), ("full", "adaptive"))}
    reasons = Counter(data[k]["reason"] for k in samples)
    return dict(totals=totals, categories=categories, costs=costs, changes=changes, reasons=reasons,
                priority_retest=qualifies(totals),
                swap=stability(data, 0), repeat=stability(data, 1), details=list(data.values()))


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    return dict(manifest=collect.verify(folder), hashes=hashes,
                scorer=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")),
                models={model: summarize(group, model, marks) for model, group in groups.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, item in result["models"].items():
        print(model, json.dumps({k: v for k, v in item.items() if k not in ("details", "categories")},
                                ensure_ascii=False, indent=2))
