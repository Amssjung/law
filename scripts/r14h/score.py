"""重建每次请求及条件分支，按案配对比较三种方案。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14g import handoff, score as prior
from scripts.r14h import collect, routing


def gold():
    """直接使用人工预标，不从程序核对结果推导正确答案。"""
    marks = {}
    labels = {"支": "支持", "反": "反驳", "缺": "不足"}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, _, _, full, no, denied, left, right, other, x, y, hard, special = line.split("|")
        entries = {full: "支支支", no: "反反支" if denied == "1" else "反支反",
                   left: "缺支缺", right: "缺缺支", other: "缺缺缺", hard: special,
                   collect.tagged(x, left): "缺支缺", collect.tagged(y, right): "缺缺支"}
        marks[claim] = {text: tuple(labels[c] for c in code) for text, code in entries.items()}
    return marks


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
        raise ValueError("缺失或多余分块")
    groups, hashes = defaultdict(dict), {}
    halves = collect.trials()
    for index, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(s, object_pairs_hook=collect.runner.unique_pairs) for s in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(rows) < 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("分块、版本或完成标记不符")
        stream = iter(rows[1:-1])
        for p in halves[half]:
            if p.identity in groups[model]:
                raise ValueError("重复题次")
            groups[model][p.identity] = p, *replay(p, model, stream)
        if list(stream):
            raise ValueError("多余回答")
    if set(groups) != set(collect.exp.WEIGHTS) or any(len(g) != 144 for g in groups.values()):
        raise ValueError("模型或题次缺失")
    return groups, hashes


def evaluate(p, result, roles, rows, truth):
    target = tuple(t[0] for t in truth)
    guess = result.prediction if result else None
    status = result.status if result else "未完成"
    alerts = result.alerts if result and result.alerts else (False, False)
    plan = routing.choose(p.claim, p.texts)
    counts = prior.metrics(guess, target)
    counts.update(n=1, calls=len(roles), extra=status != handoff.FULL,
                  single_only=roles == ["single"], review="review" in roles,
                  split="left" in roles or "right" in roles,
                  full=status == handoff.FULL, link=status == handoff.LINK,
                  wrong_full=status == handoff.FULL and (guess != target or "支持" not in target or "反驳" in target),
                  wrong_link=status == handoff.LINK and p.kind != "same",
                  uncovered=any(None in page.directions for page in plan.pages))
    for i, page in enumerate(plan.pages):
        counter = target[i] == "反驳"
        counts.update(counter=counter, alert_miss=counter and not alerts[i], alert_false=not counter and alerts[i],
                      unknown=None in page.directions,
                      rule_wrong=None not in page.directions and page.directions != truth[i][1:])
    if "review" in roles:
        first = collect.directions(rows["single"])
        counts.update(fixed=first != target and guess == target, broken=first == target and guess != target,
                      corrections=len(result.changed) if result else 0,
                      unresolved=bool(result and guess != plan.checked))
    if result and result.items:
        exact = all(e.reported == truth[i][j] for j, item in enumerate(result.items, 1)
                    for i, e in enumerate(item.evidence))
        counts.update(parts_exact=exact, hidden=not exact and guess == target)
    timings = {"ms": round(sum(rows[role]["ms"] for role in roles), 3)}
    if all("tokens" in rows[role] for role in roles):
        timings["tokens"] = sum(rows[role]["tokens"] for role in roles)
    return dict(counts=counts, costs=timings, prediction=guess, status=status, roles=roles,
                report=asdict(result) if result else None)


def qualifies(split, adaptive):
    return (adaptive["exact"] >= split["exact"] and adaptive["false_support"] <= split["false_support"]
            and adaptive["miss"] <= split["miss"] and adaptive["extra"] <= split["extra"]
            and not adaptive["wrong_full"] and not adaptive["wrong_link"]
            and 10 * adaptive["calls"] <= 9 * split["calls"])


def summarize(group, marks):
    sample, cases = {}, {}
    metrics, totals, by_kind, states = {}, {}, {}, {}
    for key, (p, results, calls, rows) in group.items():
        truth = tuple(marks[p.claim][t] for t in p.texts)
        sample[key] = p, None, None
        cases[key] = dict(key=p.key, swap=p.swap, family=p.family, kind=p.kind, truth=truth,
                          requests=len(rows), errors=sum("error" in row for row in rows.values()),
                          strategies={mode: evaluate(p, results[mode], calls[mode], rows, truth)
                                      for mode in collect.MODES})
    for mode in collect.MODES:
        counts = totals[mode] = Counter()
        kinds = by_kind[mode] = defaultdict(Counter)
        statuses = states[mode] = Counter()
        data = metrics[mode] = {}
        costs = defaultdict(list)
        for key, case in cases.items():
            item = case["strategies"][mode]
            data[key] = item["counts"]
            counts.update(item["counts"])
            kinds[case["kind"]].update(item["counts"])
            statuses[item["status"]] += 1
            for field, value in item["costs"].items():
                costs[field].append(value)
            if key[1] == 0:
                a, b = item["prediction"], cases[key[0], 1]["strategies"][mode]["prediction"]
                if a is not None and b is not None:
                    counts.update(pairs=1, changed=a != b[::-1])
        for field, values in costs.items():
            counts[field + "_median"] = round(median(values), 2)
            counts[field + "_sum"] = round(sum(values), 2)
            counts[field + "_n"] = len(values)
    draws = paired.resamples(sample)
    delta = {mode: paired.difference(sample, metrics[mode], metrics["adaptive"], "exact", draws)
             for mode in ("single", "split")}
    return dict(requests=sum(c["requests"] for c in cases.values()), errors=sum(c["errors"] for c in cases.values()),
                totals=totals, states=states, by_kind=by_kind, delta=delta,
                qualifies=qualifies(totals["split"], totals["adaptive"]), details=list(cases.values()))


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    models = {model: summarize(group, marks) for model, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, models=models,
                expand=all(item["qualifies"] for item in models.values()),
                scoring_files={str(path.relative_to(collect.exp.ROOT).as_posix()):
                               collect.exp.digest(path.read_text(encoding="utf-8"))
                               for path in map(Path, (__file__, read.__file__, paired.__file__, prior.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, summary in result["models"].items():
        print(model, json.dumps({k: v for k, v in summary.items() if k not in ("details", "by_kind")}, ensure_ascii=False))
    print("expand", result["expand"])
