"""逐条回放两种路径，在同题原文位置检查丢失的异议和被误当反证的缺项。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14g import handoff, score as prior
from scripts.r14i import attribution
from scripts.r14j import applicability as app, collect

PARTIAL = ("actor", "object", "gap")


def gold():
    labels = {"支": "支持", "反": "反驳", "缺": "不足"}
    result = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, _, _, full, no, denied, actor, obj, gap, hard, marks, other, targets = line.split("|")
        codes = {full: "支支支", no: "反反支" if denied == "1" else "反支反", hard: marks, other: "缺缺缺"}
        for text, present in zip((actor, obj, gap), targets, strict=True):
            codes[text] = "缺支缺" if present == "1" else "缺缺支"
        result[claim] = {text: tuple(labels[c] for c in code) for text, code in codes.items()}
    return result


def replay(p, model, stream):
    def observe(fields, text):
        row = next(stream, None)
        if fields["method"] == "states":
            if not isinstance(row, dict) or row.get("method") != "states":
                raise ValueError("缺记录或输出格式错位")
            # 验证原始状态后转为共用校验器识别的三值格式，不改变返回给提取程序的读数。
            normalized = dict(row, method="pages")
            if "answer" in row:
                values = row["answer"]
                if (not isinstance(values, dict) or set(values) != {"A", "B"}
                        or any(v not in app.STATES for v in values.values())):
                    raise ValueError("状态无效")
                normalized["answer"] = {k: app.direction(v, True) for k, v in values.items()}
            read.validate(normalized, dict(fields, method="pages"), False)
        else:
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
                raise ValueError("重复题次")
            groups[model][p.identity] = p, *replay(p, model, stream)
        if list(stream):
            raise ValueError("多余回答")
    if set(groups) != set(collect.exp.WEIGHTS) or any(len(g) != 168 for g in groups.values()):
        raise ValueError("模型或题次缺失")
    return groups, hashes


def errors_with_bad_rules(result, truth):
    """只在离线的审核比较层改变一个程序判断。绝不改动读数、原文或正式报告。"""
    counts = Counter()
    if not result or not result.items:
        return counts
    parts = attribution.split(result.task.claim)
    for j, item in enumerate(result.items):
        for i, cell in enumerate(item.evidence):
            if cell.checked is None:
                continue
            variants = (True, False) if cell.checked == "不足" else (None,)
            for done in variants:
                # 对单个程序核验位置注入错误，再走原比较与审核逻辑。保持模型输入与读数不变。
                pages = list(result.pages)
                findings = list(pages[i].findings)
                part = parts[j]
                action = attribution.Action(pages[i].quote, part.actor, part.verb, part.obj, done, "模拟")
                findings[j] = app.Finding(app.GAP if done is None else app.MATCH, "模拟", action)
                pages[i] = replace(pages[i], findings=tuple(findings))
                items = app.compare(parts, tuple(pages), result.replies)
                new = items[j].evidence[i]
                injected = new.checked
                status = handoff.status(items)
                proposal = status in (handoff.FULL, handoff.LINK)
                differs = cell.reported != injected
                incorrect = injected != truth[i][j + 1]
                counts.update(n=1, incorrect=incorrect, disputed=differs, escaped=differs and proposal,
                              altered_reading=cell.reported != new.reported,
                              lost_model_counter=cell.reported == "反驳" and not new.counter,
                              wrong_agreement=not differs and incorrect,
                              wrong_proposal=not differs and incorrect and proposal)
    return counts


def evaluate(p, result, roles, rows, truth):
    target = tuple(t[0] for t in truth)
    guess = result.prediction if result else None
    status = result.status if result else "未完成"
    alerts = result.alerts if result and result.alerts else (False, False)
    counts = prior.metrics(guess, target)
    counts.update(n=1, calls=len(roles), extra=status != handoff.FULL, full=status == handoff.FULL,
                  wrong_full=status == handoff.FULL and (
                      guess != target or "支持" not in target or "反驳" in target),
                  wrong_link=status == handoff.LINK, review="review" in roles)
    for i, value in enumerate(target):
        counts.update(counter=value == "反驳", alert_miss=value == "反驳" and not alerts[i],
                      alert_false=value != "反驳" and alerts[i])
    if result and result.items:
        exact = True
        for j, item in enumerate(result.items, 1):
            for i, evidence in enumerate(item.evidence):
                goal = truth[i][j]
                rule, raw = evidence.checked, evidence.reported
                exact &= raw == goal
                counts.update(known=rule is not None, unknown=rule is None,
                              wrong_rule=rule is not None and rule != goal,
                              part_miss=goal == "反驳" and raw != "反驳",
                              part_counter=goal == "反驳",
                              part_alert_miss=goal == "反驳" and not evidence.counter,
                              dispute=rule is not None and rule != raw,
                              unsafe=(rule is None or rule != raw) and status in (handoff.FULL, handoff.LINK))
                if p.kind in PARTIAL and goal == "不足" and "支持" in truth[i][1:]:
                    counts.update(missing=1, missing_counter=raw == "反驳", missing_support=raw == "支持")
        counts.update(parts_exact=exact, hidden=not exact and guess == target, parts_n=1)
    costs = dict(ms=round(sum(rows[r]["ms"] for r in roles), 3))
    if all("tokens" in rows[r] for r in roles):
        costs["tokens"] = sum(rows[r]["tokens"] for r in roles)
    return dict(counts=counts, prediction=guess, status=status, alerts=alerts, roles=roles, costs=costs)


def qualifies(old, new, changes, faults):
    return (not old["failed"] and not new["failed"] and new["exact"] > old["exact"]
            and old["missing"] == new["missing"] == 72 and new["missing_counter"] < old["missing_counter"]
            and all(new[k] <= old[k] for k in ("false_support", "miss", "alert_false", "changed", "extra"))
            and not changes["lost_true"] and not new["wrong_full"] and not new["wrong_link"]
            and not new["unsafe"] and not faults["escaped"] and not faults["lost_model_counter"]
            and not faults["altered_reading"])


def summarize(group, marks):
    sample, cases = {}, {}
    faults = Counter()
    for key, (p, selected, results, calls, rows) in group.items():
        truth = tuple(marks[p.claim][t] for t in p.texts)
        sample[key] = p, None, None
        entries = {mode: evaluate(p, results[mode], calls[mode], rows, truth) for mode in collect.MODES}
        fault = errors_with_bad_rules(results["separate"], truth)
        faults.update(fault)
        cases[key] = dict(key=p.key, swap=p.swap, family=p.family, kind=p.kind, selected=selected,
                          truth=truth, requests=len(rows), errors=sum("error" in row for row in rows.values()),
                          strategies=entries, faults=fault,
                          reports={m: asdict(results[m]) if results[m] else None for m in ("previous", "separate")})
    totals, by_kind, changes, states, delta = {}, defaultdict(lambda: defaultdict(Counter)), {}, {}, {}
    for mode in collect.MODES:
        totals[mode] = total = Counter()
        changes[mode], states[mode] = Counter(), Counter()
        costs = defaultdict(list)
        for key, case in cases.items():
            item = case["strategies"][mode]
            counts = item["counts"].copy()
            if key[1] == 0:
                a, b = item["prediction"], cases[key[0], 1]["strategies"][mode]["prediction"]
                if a is not None and b is not None:
                    counts.update(pairs=1, changed=a != b[::-1])
            total.update(counts)
            by_kind[case["kind"]][mode].update(counts)
            states[mode][item["status"]] += 1
            for field, value in item["costs"].items():
                costs[field].append(value)
            old = case["strategies"]["previous"]
            for i, (was, now) in enumerate(zip(old["alerts"], item["alerts"], strict=True)):
                counter = case["truth"][i][0] == "反驳"
                changes[mode].update(lost_true=counter and was and not now,
                                     removed_false=not counter and was and not now,
                                     added_false=not counter and not was and now)
        for field, values in costs.items():
            total[field + "_sum"] = round(sum(values), 2)
            total[field + "_median"] = round(median(values), 2)
    draws = paired.resamples(sample)
    for mode in ("separate", "adaptive"):
        before, after = ({k: c["strategies"][m]["counts"] for k, c in cases.items()} for m in ("previous", mode))
        delta[mode] = paired.difference(sample, before, after, "exact", draws)
    errors = sum(c["errors"] for c in cases.values())
    return dict(totals=totals, by_kind=by_kind, states=states, delta=delta, changes=changes, faults=faults,
                requests=sum(c["requests"] for c in cases.values()), errors=errors,
                selected=Counter(c["selected"] for c in cases.values()),
                qualifies=not errors and qualifies(totals["previous"], totals["adaptive"], changes["adaptive"], faults),
                details=list(cases.values()))


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    models = {model: summarize(group, marks) for model, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, models=models,
                expand=all(data["qualifies"] for data in models.values()),
                scoring_files={p.relative_to(collect.exp.ROOT).as_posix(): collect.exp.digest(p.read_text(encoding="utf-8"))
                               for p in map(Path, (__file__, read.__file__, paired.__file__, prior.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, summary in result["models"].items():
        print(model, json.dumps({k: v for k, v in summary.items() if k not in ("details", "by_kind")},
                                ensure_ascii=False))
    print("expand", result["expand"])
