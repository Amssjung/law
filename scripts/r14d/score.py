"""同题同次序复算。逐段二取三只做对照，不写回任何角色或审核结果。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14c import review, score as prior
from scripts.r14d import collect, panel

ALERTS = ("single", "previous", "single_priority", "priority", "all")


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
            if (trial != p or not isinstance(row, dict) or type(row.get("slot")) is not int
                    or fields["role"] in answers):
                raise ValueError("重复或错误的角色记录")
            read.validate(row, fields, False)
            answers[fields["role"]] = row
    expected = {p.identity for half in collect.trials() for p in half}
    if (set(groups) != set(collect.exp.WEIGHTS) or any(set(g) != expected for g in groups.values())
            or any(set(a) != set(panel.ROLES) for g in groups.values() for _, a in g.values())):
        raise ValueError("模型、案组或角色不全")
    return groups, hashes


def gold():
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, _, _, pos, neg, other_pos, other_neg, weak, other_weak = line.split("|")
        marks[pos], marks[neg] = ("支持", "不足"), ("反驳", "不足")
        marks[other_pos], marks[other_neg] = ("不足", "支持"), ("不足", "反驳")
        marks[weak] = marks[other_weak] = ("不足", "不足")
    return {"new": marks, "r14c": prior.gold()}


def majority(votes):
    return next((direction for direction in votes if votes.count(direction) >= 2), None)


def directions(row):
    return None if "error" in row else (row["answer"]["A"], row["answer"]["B"])


def evaluate(p, rows, model, marks):
    # 只在通过冻结清单校验的虚构材料上模拟授权。角色比较不接收预标。
    case = f"{p.suite}/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    task = panel.Task(frame, p.claim, str(p.identity), model)
    readings = {role: directions(rows[role]) for role in panel.ROLES}
    receipts = [panel.Receipt(task, role, value) for role, value in readings.items()]
    report = panel.compare(task, receipts, lambda: (task, review.Access(True, True)))
    failed = any(v is None for v in readings.values())
    if bool(report.findings) == failed:
        raise ValueError("成功角色未交齐或失败记录包含候选")
    truth = tuple(marks[p.suite][t][p.slot] for t in p.texts)
    baseline = readings["check"]
    candidate = tuple(majority(f.votes) for f in report.findings) if not failed else None
    stats = Counter(n=1, failed=failed, vote=candidate == truth,
                    tie=not failed and None in candidate, improved=baseline != truth and candidate == truth,
                    regressed=baseline == truth and candidate != truth)
    for role, value in readings.items():
        stats[role] = int(value == truth)
    shared = not failed and all(len(set(f.votes)) == 1 for f in report.findings)
    stats["unanimous"] = int(shared)
    stats["unanimous_wrong"] = int(shared and baseline != truth)
    stats["wrong_with_dissent"] = int(not failed and None not in candidate and candidate != truth and not shared)
    single = review.assess(review.Reading(frame, p.claim, baseline))
    for i, expected in enumerate(truth):
        finding = None if failed else report.findings[i]
        rule = single.evidence[i].checked if single.evidence else None
        if finding:
            same = len(set(finding.votes)) == 1
            wrong = same and finding.check != expected
            stats.update(agreed_pages=same, shared_wrong_pages=wrong,
                         rule_challenges=wrong and rule is not None and rule != finding.check,
                         rule_unknown=wrong and rule is None, rule_shares_error=wrong and rule == finding.check,
                         correct_minority=candidate[i] not in (None, expected) and expected in finding.votes,
                         vote_missed_counter=expected == "反驳" and candidate[i] != expected)
        counter = expected == "反驳"
        one = baseline is not None and baseline[i] == "反驳"
        alerts = (one, one or rule == "反驳", rule == "反驳" or (rule is None and one),
                  bool(finding and finding.alert == "优先核对反证"), bool(finding and finding.alert))
        stats["counter_pages"] += counter
        for name, alert in zip(ALERTS, alerts, strict=True):
            stats[name + "_hit"] += counter and alert
            stats[name + "_miss"] += counter and not alert
            stats[name + "_false"] += not counter and alert
    return stats, dict(key=p.key, family=p.family, slot=p.slot, swap=p.swap, claim=p.claim, expected=truth,
                       majority=candidate, report=asdict(report), counts=stats)


def summarize(group, model, marks, suite):
    total, categories = Counter(), defaultdict(Counter)
    data, before, after, samples, timing = {}, {}, {}, {}, defaultdict(list)
    for key, (p, rows) in group.items():
        counts, detail = evaluate(p, rows, model, marks)
        total.update(counts)
        categories[p.group].update(counts)
        data[key] = detail
        samples[key] = p, None, None
        before[key] = {"exact": counts["check"]}
        after[key] = {"exact": counts["vote"]}
        for field in ("ms", "tokens"):
            if field in rows["check"]:
                timing["one_" + field].append(rows["check"][field])
            if all(field in r for r in rows.values()):
                timing["three_" + field].append(sum(r[field] for r in rows.values()))
    for key, (p, rows) in group.items():
        if p.swap:
            continue
        other = (p.suite, p.key, 1, p.slot)
        for name, left, right in (("single", directions(rows["check"]), directions(group[other][1]["check"])),
                                  ("vote", data[key]["majority"], data[other]["majority"])):
            if left is not None and right is not None:
                total[name + "_pairs"] += 1
                total[name + "_changed"] += left != right[::-1]
    summary = dict(totals=total, groups=categories, medians={k: round(median(v), 2) for k, v in timing.items()},
                   issues=[v for v in data.values() if any(not v["counts"][role] for role in panel.ROLES)
                           or v["counts"]["all_false"] or v["counts"]["all_miss"]])
    if suite == "new":
        summary["delta"] = paired.difference(samples, before, after, "exact", paired.resamples(samples))
    return summary, data


def common_errors(left, right):
    same = Counter()
    issues = []
    if set(left) != set(right):
        raise ValueError("跨模型配对缺失")
    for key, a in left.items():
        b = right[key]
        if a["claim"] != b["claim"] or a["expected"] != b["expected"]:
            raise ValueError("跨模型任务不一致")
        if not a["report"]["findings"] or not b["report"]["findings"]:
            continue
        for x, y, expected in zip(a["report"]["findings"], b["report"]["findings"], a["expected"], strict=True):
            if x["quote"] != y["quote"] or x["page"] != y["page"]:
                raise ValueError("两款模型材料不一致")
            values = {f[role] for f in (x, y) for role in panel.ROLES}
            same["pages"] += 1
            same["unanimous"] += len(values) == 1
            if len(values) == 1 and x["check"] != expected:
                issues.append(dict(key=key, claim=a["claim"], expected=expected, source=x))
    return dict(counts=same, wrong=len(issues), issues=issues)


def report(folder):
    groups, hashes = inputs(folder)
    result = dict(hashes=hashes, scoring=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")))
    marks = gold()
    for suite in ("new", "r14c"):
        models, comparisons = {}, {}
        for name, group in groups.items():
            selected = {k: v for k, v in group.items() if k[0] == suite}
            models[name], comparisons[name] = summarize(selected, name, marks, suite)
        result[suite] = dict(models=models, shared=common_errors(*comparisons.values()))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    for suite in ("new", "r14c"):
        for model, summary in data[suite]["models"].items():
            print(suite, model, dict(summary["totals"]), summary["medians"], summary.get("delta"))
        print(suite, "six-way errors", data[suite]["shared"]["wrong"])
