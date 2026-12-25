"""同一份逐段回答只读回放。单列未覆盖、误拦、漏过及原有错误。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.r14 import read, score as baseline
from scripts.r14a import score as prior
from scripts.r14b import collect, events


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
            raise ValueError("分块版本、行数或完成标记不符")
        for (p, fields, _), row in zip(collect.plan(half), rows[1:-1], strict=True):
            key = p.key, fields["swap"]
            if key in groups[model]:
                raise ValueError("重复作答")
            groups[model][key] = p, read.validate(row, fields, False), row
    expected = {(p.key, swap) for half in collect.trials() for p, swap in half}
    if set(groups) != set(collect.exp.WEIGHTS) or any(set(g) != expected for g in groups.values()):
        raise ValueError("模型配对不全")
    return groups, hashes


def checks(p, claim, answer):
    if "error" in answer:
        return ()
    case = str(p.family)
    return events.review(case, claim, tuple(events.Source(case, t) for t in p.texts), (answer["A"], answer["B"]))


def expected(p):
    if p.label == "冲突":
        return p.first_stance, "支持" if p.first_stance == "反驳" else "反驳"
    return tuple(p.label if page in p.refs else "不足" for page in "AB")


def assess(p, answer):
    pages = checks(p, p.claim, answer)
    hold = any(page.hold for page in pages)
    covered = len(pages) == 2 and all(page.direction is not None for page in pages)
    counts = baseline.assess(p, answer)
    for before, after in (("old", "target"), ("extra", "stack")):
        for suffix in ("correct", "wrong", "risk"):
            counts[after + "_" + suffix] = counts[before + "_" + suffix] and not hold
        for gate in (before, after):
            counts[gate + "_held_correct"] = counts["exact"] and not counts[gate + "_correct"]
    truth = expected(p)
    counts.update(covered=covered, uncovered_leak=not covered and counts["target_wrong"],
                  checked_pages=sum(page.direction is not None for page in pages),
                  rule_errors=sum(page.direction not in (None, t) for page, t in zip(pages, truth)),
                  missed_refute=sum(t == "反驳" and answer.get(k) != t for k, t in zip("AB", truth)),
                  false_refute=sum(t == "不足" and answer.get(k) == "反驳" for k, t in zip("AB", truth)))
    return counts, pages


def describe(group, paired=False):
    totals, by_group, reasons = Counter(), defaultdict(Counter), Counter()
    before, after, issues = {}, {}, []
    for key, (p, answer, _) in group.items():
        counts, pages = assess(p, answer)
        totals.update(counts)
        by_group[p.group].update(counts)
        reasons.update(page.reason for page in pages if page.hold)
        for prefix, rows in (("old", before), ("target", after)):
            rows[key] = {k: counts[prefix + "_" + k] for k in ("correct", "wrong", "risk")}
        if not counts["exact"] or counts["rule_errors"] or any(page.hold for page in pages):
            issues.append(dict(family=p.family, key=p.key, swap=key[1], expected=expected(p), answer=answer,
                               checks=[asdict(page) for page in pages], counts=counts))
    result = dict(totals=totals, groups=by_group, disagreements=reasons, issues=issues)
    if paired:
        draws = baseline.resamples(group)
        result["delta"] = {k: baseline.difference(group, before, after, k, draws) for k in ("correct", "wrong", "risk")}
    return result


def split_replay(group):
    """旧并列题只查子项，不把结果合入新题或重算整句。"""
    marks = prior.gold()
    counts = Counter()
    for p, rows in group.values():
        for j, (claim, row) in enumerate(zip(prior.claims.split_claim(p.claim), rows, strict=True), 1):
            pages = checks(p, claim, row.get("answer", {"error": "failure"}))
            counts["n"] += 2
            counts["failed_pages"] += 2 - len(pages)
            for page, text in zip(pages, p.texts):
                wrong = page.reported != marks[text][j]
                counts["covered"] += page.direction is not None
                counts["wrong"] += wrong
                counts["flagged_wrong"] += page.hold and wrong
                counts["flagged_correct"] += page.hold and not wrong
    return counts


def report(folder, r14=None, r14a=None):
    groups, hashes = inputs(folder)
    result = dict(hashes=hashes, models={m: describe(g, True) for m, g in groups.items()})
    if r14:
        old, result["r14_hashes"] = read.read(r14)
        result["r14"] = {m + "/" + mode: describe(g) for (m, method, mode), g in old.items() if method == "pages"}
    if r14a:
        previous, result["r14a_hashes"] = prior.inputs(r14a)
        result["r14a"] = {m: split_replay(g) for (m, length, mode), g in previous.items()
                          if (length, mode) == ("full", "split")}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--r14", type=Path)
    parser.add_argument("--r14a", type=Path)
    args = parser.parse_args()
    data = report(args.folder, args.r14, args.r14a)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    for model, summary in data["models"].items():
        print(model, dict(summary["totals"]), summary["delta"])
