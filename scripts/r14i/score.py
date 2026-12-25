"""从冻结记录重建每条分支。按同一原文位置检查复核省略前后的反证提示。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14g import handoff, score as prior
from scripts.r14h import routing, score as history
from scripts.r14i import attribution, collect, policy


def gold():
    """整句和两个子项预标独立于解析器。切换案件后，同一原文的方向可变。"""
    labels = {"支": "支持", "反": "反驳", "缺": "不足"}
    result = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, first, _, alternate, full, no, denied, switch, opposite, weak, other = line.split("|")
        single = {full: "支支支", no: "反反支" if denied == "1" else "反支反", switch: "缺支缺",
                  opposite: "缺支缺", weak: "缺支缺", other: "缺缺缺"}
        joint = {switch: "支支支", full: "缺支缺", opposite: "反支反", other: "缺缺缺"}
        for target, marks in ((claim, single), (first + "且" + alternate, joint)):
            result[target] = {text: tuple(labels[c] for c in code) for text, code in marks.items()}
    return result


def replay(p, model, stream):
    def observe(fields, text):
        row = next(stream, None)
        read.validate(row, fields, False)
        return row

    return collect.exercise(p, model, observe)


def inputs(folder):
    seal = collect.verify(folder)
    paths = [folder / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("分块不全或多余")
    groups, hashes = defaultdict(dict), {}
    halves = collect.trials()
    for index, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(line, object_pairs_hook=collect.runner.unique_pairs) for line in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(rows) < 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("分块、版本或完成标记不符")
        stream = iter(rows[1:-1])
        for p in halves[half]:
            if p.identity in groups[model]:
                raise ValueError("题次重复")
            groups[model][p.identity] = p, *replay(p, model, stream)
        if list(stream):
            raise ValueError("多余回答")
    if set(groups) != set(collect.exp.WEIGHTS) or any(len(g) != 216 for g in groups.values()):
        raise ValueError("题次缺失")
    return groups, hashes


def evaluate(p, result, roles, rows, truth, mode):
    expected = tuple(t[0] for t in truth)
    prediction = result.prediction if result else None
    alerts = result.alerts if result and result.alerts else (False, False)
    status = result.status if result else "未完成"
    plan = (routing if mode == "baseline" else attribution).choose(p.claim, p.texts)
    counts = prior.metrics(prediction, expected)
    counts.update(n=1, calls=len(roles), review="review" in roles,
                  split=any(role.endswith("left") or role.endswith("right") for role in roles),
                  extra=status != handoff.FULL, full=status == handoff.FULL,
                  wrong_full=status == handoff.FULL and (
                      prediction != expected or "支持" not in expected or "反驳" in expected),
                  wrong_link=status == handoff.LINK, held_error=prediction != expected and status != handoff.FULL,
                  corrections=len(result.changed) if result else 0)
    for i, label in enumerate(expected):
        counter = label == "反驳"
        checked = plan.pages[i].directions if plan.pages else (None, None)
        counts.update(counter=counter, alert_miss=counter and not alerts[i],
                      alert_false=not counter and alerts[i], alerts=alerts[i],
                      conflict_miss=counter and "支持" in expected and not alerts[i],
                      covered=None not in checked,
                      rule_wrong=sum(v is not None and v != truth[i][j] for j, v in enumerate(checked, 1)))
    if result and result.items:
        exact = all(e.reported == truth[i][j] for j, item in enumerate(result.items, 1)
                    for i, e in enumerate(item.evidence))
        counts.update(parts_exact=exact, hidden=prediction == expected and not exact)
    costs = {"ms": round(sum(rows[r]["ms"] for r in roles), 3)}
    if all("tokens" in rows[r] for r in roles):
        costs["tokens"] = sum(rows[r]["tokens"] for r in roles)
    return dict(counts=counts, roles=roles, prediction=prediction, alerts=alerts, status=status,
                costs=costs, report=asdict(result) if result else None)


def transitions(before, after, truth):
    changes = Counter()
    for i, (old, new) in enumerate(zip(before["alerts"], after["alerts"], strict=True)):
        counter = truth[i][0] == "反驳"
        changes.update(lost_true=old and not new and counter, removed_false=old and not new and not counter,
                       added_false=new and not old and not counter)
    changes.update(changed_answer=before["prediction"] != after["prediction"],
                   skipped="review" in before["roles"] and "review" not in after["roles"])
    return changes


def decisions(totals, cohorts, changes):
    bound, lean, focused = (totals[m] for m in policy.MODES[1:])
    single = cohorts["single"]
    cover = (single["bound"]["covered"] > single["baseline"]["covered"]
             and single["bound"]["rule_wrong"] == 0)
    reduce = (not bound["failed"] and not lean["failed"] and lean["exact"] >= bound["exact"]
              and lean["calls"] < bound["calls"] and lean["tokens_sum"] < bound["tokens_sum"]
              and not changes["lost_true"] and not lean["wrong_full"] and not lean["wrong_link"]
              and not lean["conflict_miss"] and all(lean[k] <= bound[k] for k in (
                  "false_support", "miss", "alert_miss", "alert_false", "extra")))
    replace = (not focused["failed"] and focused["exact"] > lean["exact"]
               and all(g["focused"][k] <= g["selective"][k] for g in cohorts.values()
                       for k in ("false_support", "miss", "wrong_full")))
    return dict(coverage=cover, selective=reduce, focused=replace)


def summarize(group, marks):
    sample, cases = {}, {}
    cohorts = {"single": defaultdict(Counter), "joint": defaultdict(Counter)}
    by_kind, statuses = defaultdict(lambda: defaultdict(Counter)), defaultdict(Counter)
    totals, delta, changes = {}, {}, Counter()
    for key, (p, results, calls, rows) in group.items():
        truth = tuple(marks[p.claim][text] for text in p.texts)
        cohort = "joint" if p.kind.startswith("joint_") else "single"
        sample[key] = p, None, None
        entries = {m: evaluate(p, results[m], calls[m], rows, truth, m) for m in policy.MODES}
        transition = transitions(entries["bound"], entries["selective"], truth)
        changes.update(transition)
        cases[key] = dict(key=p.key, swap=p.swap, family=p.family, kind=p.kind, cohort=cohort,
                          truth=truth, requests=len(rows), errors=sum("error" in r for r in rows.values()),
                          strategies=entries, transition=transition)
    for mode in policy.MODES:
        total, costs = Counter(), defaultdict(list)
        for key, case in cases.items():
            # 旧版不处理双主体。保留交回人工的记录，不纳入同题对照。
            if mode == "baseline" and case["cohort"] == "joint":
                continue
            item = case["strategies"][mode]
            count = item["counts"].copy()
            if key[1] == 0:
                a, b = item["prediction"], cases[key[0], 1]["strategies"][mode]["prediction"]
                if a is not None and b is not None:
                    count.update(pairs=1, changed=a != b[::-1])
            total.update(count)
            cohorts[case["cohort"]][mode].update(count)
            by_kind[case["kind"]][mode].update(count)
            statuses[mode][item["status"]] += 1
            for field, value in item["costs"].items():
                costs[field].append(value)
        for field, values in costs.items():
            total[field + "_sum"] = round(sum(values), 2)
            total[field + "_median"] = round(median(values), 2)
        totals[mode] = total
    for old, new in zip(policy.MODES, policy.MODES[1:]):
        eligible = {k: v for k, v in sample.items() if old != "baseline" or cases[k]["cohort"] == "single"}
        before, after = ({k: cases[k]["strategies"][m]["counts"] for k in eligible} for m in (old, new))
        delta[new] = paired.difference(eligible, before, after, "exact", paired.resamples(eligible))
    return dict(totals=totals, cohorts=cohorts, by_kind=by_kind, statuses=statuses, delta=delta, changes=changes,
                gates=decisions(totals, cohorts, changes), requests=sum(c["requests"] for c in cases.values()),
                errors=sum(c["errors"] for c in cases.values()), details=list(cases.values()))


def old_cases():
    marks = history.gold()
    counts = Counter()
    cases = {(p.claim, text) for half in collect.previous.trials() for p in half for text in p.texts}
    for claim, text in cases:
        expected = marks[claim][text]
        before = routing.choose(claim, (text, text)).pages[0].directions
        plan = attribution.choose(claim, (text, text))
        after = plan.pages[0].directions if plan.pages else (None, None)
        counts.update(n=1, previous=None not in before, covered=None not in after,
                      lost=None not in before and None in after,
                      wrong=None not in after and after != expected[1:])
    return counts


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    models = {model: summarize(group, marks) for model, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, models=models, history=old_cases(),
                gates={k: all(r["gates"][k] for r in models.values()) for k in ("coverage", "selective", "focused")},
                scoring_files={path.relative_to(collect.exp.ROOT).as_posix():
                               collect.exp.digest(path.read_text(encoding="utf-8"))
                               for path in map(Path, (__file__, read.__file__, paired.__file__,
                                                      prior.__file__, history.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, summary in result["models"].items():
        print(model, json.dumps({k: v for k, v in summary.items()
                                 if k not in ("details", "by_kind", "cohorts")}, ensure_ascii=False))
    print("history", result["history"], "gates", result["gates"])
