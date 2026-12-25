"""先核对来源、配置及尝试次数，再按每段原文评分。"""
import argparse
import json
import math
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14a import claims, collect


def gold():
    # 整句和子项的预标直接来自文件列，不调用待测拆分或合并逻辑。
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, _, yes, no, denied, left, right, other = line.split("|")
        marks[yes] = ("支持", "支持", "支持")
        marks[no] = ("反驳", "反驳", "支持") if denied == "1" else ("反驳", "支持", "反驳")
        marks[left] = ("不足", "支持", "不足")
        marks[right] = ("不足", "不足", "支持")
        marks[other] = ("不足", "不足", "不足")
    return marks


def validate(rows, index, seal):
    name, half = collect.exp.BLOCKS[index]
    expected = dict(manifest=seal, block=index, model=name)
    if (len(rows) != 362 or json.dumps(rows[0], sort_keys=True) != json.dumps(expected, sort_keys=True)
            or json.dumps(rows[-1]) != '{"complete": true}'):
        raise ValueError("分块不完整或版本不符")
    for (p, fields, _), row in zip(collect.plan(half), rows[1:-1], strict=True):
        if not isinstance(row, dict) or type(row.get("part")) is not int:
            raise ValueError("分项序号不符")
        read.validate(row, fields, False)
        yield (name, fields["length"], fields["mode"]), (p.key, p.swap), p, row


def inputs(folder):
    seal = collect.verify(folder)
    groups, hashes = defaultdict(dict), {}
    paths = [folder / f"block-{i}.jsonl" for i in range(4)]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("需要四个独立分块")
    for i, path in enumerate(paths):
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(line, object_pairs_hook=collect.runner.unique_pairs)
                for line in raw.decode().splitlines()]
        for config, key, p, row in validate(rows, i, seal):
            trial, parts = groups[config].setdefault(key, (p, []))
            if trial != p or row["part"] != len(parts):
                raise ValueError("不同案组、原文或子项不能混用")
            parts.append(row)
    expected = {(p.key, p.swap) for half in collect.trials() for p in half}
    if (len(groups) != 8 or any(set(g) != expected for g in groups.values())
            or any(len(parts) != (2 if mode == "split" else 1)
                   for (_, _, mode), group in groups.items() for _, parts in group.values())):
        raise ValueError("题目或分项不全")
    return groups, hashes


def assess(p, rows, marks):
    expected, first, second = (dict(zip("AB", pair, strict=True))
                               for pair in zip(*(marks[t] for t in p.texts), strict=True))
    split = len(rows) == 2
    if split:
        review = claims.review(p.claim, *(r.get("answer") for r in rows))
        answer = review["answer"]
    else:
        answer = rows[0].get("answer")
    result = answer or {}
    values = set(result.values())
    exact = answer == expected
    flags = dict(n=1, exact=exact, failure=answer is None,
                 unsupported=p.kind in ("部分", "分散") and "支持" in values,
                 missed_support="支持" in expected.values() and "支持" not in values,
                 missed_refute=any(v == "反驳" and result.get(k) != v for k, v in expected.items()),
                 conflict_to_one=p.kind == "冲突" and len(values & {"支持", "反驳"}) == 1,
                 false_refute=any(v == "反驳" and expected[k] != v for k, v in result.items()))
    if split:
        flags["all_parts"] = rows[0].get("answer") == first and rows[1].get("answer") == second
        flags["hidden_error"] = exact and not flags["all_parts"]
    return flags, answer, expected


def describe(group, marks):
    total, kinds, categories = Counter(), defaultdict(Counter), defaultdict(Counter)
    metrics, normalized, issues = {}, {}, []
    times, tokens, per_call = [], [], []
    for key, (p, rows) in group.items():
        flags, answer, expected = assess(p, rows, marks)
        metrics[key] = flags
        total.update(flags)
        kinds[p.kind].update(flags)
        categories[p.group].update(flags)
        if answer is not None:
            normalized[key] = (answer["A"], answer["B"])[::-1] if p.swap else (answer["A"], answer["B"])
        if not flags["exact"] or flags.get("hidden_error"):
            issues.append(dict(family=p.family, key=p.key, swap=p.swap, kind=p.kind, expected=expected,
                               result=answer, parts=[row.get("answer") for row in rows]))
        times.append(sum(row["ms"] for row in rows))
        if all("tokens" in row for row in rows):
            tokens.append(sum(row["tokens"] for row in rows))
            per_call.extend(row["tokens"] for row in rows)
    for key, swap in group:
        if swap:
            a, b = (key, 0), (key, 1)
            total["both"] += metrics[a]["exact"] and metrics[b]["exact"]
            total["comparable"] += a in normalized and b in normalized
            total["changed"] += a in normalized and b in normalized and normalized[a] != normalized[b]
    cost = dict(calls=sum(len(rows) for _, rows in group.values()), median_ms=round(median(times), 2),
                p95_ms=round(sorted(times)[math.ceil(len(times) * .95) - 1], 2), measured=len(tokens),
                median_tokens=median(tokens) if tokens else None, max_single=max(per_call, default=None),
                median_single=median(per_call) if per_call else None)
    return dict(total=total, by_kind=kinds, by_group=categories, cost=cost, issues=issues), metrics


def report(folder):
    groups, hashes = inputs(folder)
    results, metrics, comparisons = {}, {}, {}
    marks = gold()
    for config, group in groups.items():
        results["/".join(config)], metrics[config] = describe(group, marks)
    paired_group = {key: (p, None, None) for key, (p, _) in next(iter(groups.values())).items()}
    draws = paired.resamples(paired_group)
    for name in collect.exp.WEIGHTS:
        for before, after in ((0, 2), (1, 3), (0, 1), (2, 3)):
            a, b = (name, *collect.VARIANTS[before]), (name, *collect.VARIANTS[after])
            comparisons["/".join(a) + " -> " + "/".join(b)] = paired.difference(
                paired_group, metrics[a], metrics[b], "exact", draws)
    return dict(inputs=hashes, results=results, comparisons=comparisons,
                scoring={p.name: collect.exp.digest(p.read_text(encoding="utf-8"))
                         for p in map(Path, (__file__, read.__file__, paired.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for name, group in result["results"].items():
        print(name, dict(group["total"]), group["cost"])
