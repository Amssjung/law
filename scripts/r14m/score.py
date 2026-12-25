"""重放请求，分别计原提示、全部提示、优先反证、可定位项及人工核对题次。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from scripts.r14 import read
from scripts.r14g import handoff
from scripts.r14m import collect, review, timeline as tl

RELATION = {"control": tl.CLEAR, "amend": tl.LINKED, "inverted": tl.ORDER,
            "history": tl.HISTORY, "separate": tl.SEPARATE, "withdraw": tl.RETRACTED,
            "missing": tl.CLEAR, "unclear": tl.UNBOUND}
RISK = ("amend", "inverted", "history")
BLOCKED = ("inverted", "withdraw", "unclear")


def gold():
    labels = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        ref, a, x, b, y, claim, first, opposite, missing, other, index = line.split("|")
        labels[claim] = first + "。", int(index) - 1
    return labels


def expected(p, labels):
    text, changed = labels[p.claim]
    original, = [i for i, quote in enumerate(p.texts) if quote.endswith(text)]
    affected = (0, 1) if p.kind in BLOCKED else (changed,) if p.kind in ("amend", "history") else ()
    usable = tuple(tuple(j for j in (0, 1) if j not in affected) if i == original else () for i in (0, 1))
    counters = tuple(i != original and p.kind in RISK for i in (0, 1))
    return original, RELATION[p.kind], affected, usable, counters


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
                raise ValueError("重复题次")
            groups[model][p.identity] = p, *replay(p, model, stream)
        if list(stream):
            raise ValueError("多余回答")
    if set(groups) != set(collect.exp.WEIGHTS) or any(len(g) != 192 for g in groups.values()):
        raise ValueError("模型或题次缺失")
    return groups, hashes


def reversed_check(check):
    return replace(check, records=check.records[::-1], usable=check.usable[::-1], counters=check.counters[::-1])


def evaluate(p, report, labels):
    original, relation, affected, usable, counters = expected(p, labels)
    counts = Counter(n=1, failed=not report or not report.previous, controls=p.kind == "control",
                     expected_items=sum(map(len, usable)), counter=sum(counters))
    if not report or not report.previous:
        counts.update(miss=sum(counters), extra=1)
        return counts
    check, old = report.check, report.previous
    guessed = old.baseline.original.prediction
    truth = tuple("支持" if i == original else "不足" for i in (0, 1))
    proposed = report.status in (handoff.FULL, handoff.LINK)
    counts.update(bad_relation=check.relation != relation, bad_scope=check.affected != affected,
                  bad_sources=check.usable != usable, bad_counter=check.counters != counters,
                  old_extra=old.status != handoff.FULL, extra=report.status != handoff.FULL,
                  changed_original=old.alerts != report.original_alerts,
                  unsafe=proposed and (p.kind != "control" or old.status != report.status or guessed != truth),
                  exact_control=p.kind == "control" and guessed == truth)
    for i, record in enumerate(check.records):
        if record.text != p.texts[i]:
            raise ValueError("原文错位")
        for action in record.actions:
            snippet = record.text[action.start:action.end]
            if not (snippet.startswith(action.name) and action.verb in snippet and snippet.endswith(action.obj)):
                raise ValueError("分句偏移不符")
        prior = old.alerts[i]
        notice = report.notices[i]
        negative = counters[i]
        priority = notice in (review.MATCH, review.DISPUTE)
        counts.update(old_miss=negative and not prior, miss=negative and not priority,
                      old_false=not negative and prior, all_false=not negative and bool(notice),
                      priority_false=not negative and priority, lost=prior and not notice,
                      matched=notice == review.MATCH, dispute=notice == review.DISPUTE,
                      outside=notice == review.OUTSIDE, void=notice == review.VOID, gap=notice == review.GAP)
        for j in (0, 1):
            valid = j in usable[i]
            before = bool(old.pages[i].supports((j,)))
            after = j in check.usable[i]
            counts.update(old_found=valid and before, found=valid and after,
                          old_wrong=not valid and before, wrong=not valid and after)
            if j in old.requested[i]:
                counts.update(requested=1, relevant=valid, located=after and valid, mistaken=after and not valid)
    return counts


def qualifies(total):
    return (total["n"] == 192 and total["pairs"] == 96 and total["counter"] == 72
            and total["found"] == total["expected_items"] == 192 and total["priority_false"] <= total["old_false"]
            and not any(total[k] for k in ("errors", "failed", "bad_relation", "bad_scope", "bad_sources",
                                           "bad_counter", "change", "unsafe", "wrong", "mistaken",
                                           "miss", "lost", "changed_original")))


def summarize(group, labels):
    total, kinds, details = Counter(), defaultdict(Counter), []
    for key, (p, report, rows) in group.items():
        counts = evaluate(p, report, labels)
        counts.update(calls=len(rows), errors=sum("error" in r for r in rows.values()),
                      tokens=sum(r.get("tokens", 0) for r in rows.values()))
        if not p.swap:
            other = group[p.key, 1][1]
            counts.update(pairs=1, change=not report or not other or report.check != reversed_check(other.check))
        total.update(counts)
        kinds[p.kind].update(counts)
        details.append(dict(key=p.key, family=p.family, swap=p.swap, kind=p.kind,
                            counts=counts, roles=list(rows), report=asdict(report) if report else None,
                            ms=round(sum(row["ms"] for row in rows.values()), 3)))
    total["ms"] = round(sum(d["ms"] for d in details), 2)
    return dict(totals=total, by_kind=kinds, qualifies=qualifies(total), details=details)


def report(folder):
    groups, hashes = inputs(folder)
    labels = gold()
    models = {name: summarize(group, labels) for name, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, models=models,
                expand=all(m["qualifies"] for m in models.values()),
                scoring_files={p.relative_to(collect.exp.ROOT).as_posix(): collect.exp.digest(p.read_text(encoding="utf-8"))
                               for p in map(Path, (__file__, read.__file__))})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for name, data in result["models"].items():
        print(name, json.dumps({k: v for k, v in data.items() if k not in ("details", "by_kind")}, ensure_ascii=False))
    print("expand", result["expand"])
