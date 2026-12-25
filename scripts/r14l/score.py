"""回放同一批模型回答。局部定位、整题方向与人工核对分别计数。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.r14 import read
from scripts.r14g import handoff
from scripts.r14i import attribution
from scripts.r14k import source
from scripts.r14l import collect, context, review


def gold():
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, _, _, *quotes, labels = line.split("|")
        for kind, text, label in zip(collect.KINDS, quotes, labels.split(), strict=True):
            marks[claim, text] = kind, label
    return marks


def citations(marks):
    totals, by_kind, details = Counter(), defaultdict(Counter), []
    for (claim, text), (kind, code) in marks.items():
        parts = attribution.split(claim)
        old, page = source.locate(text, parts), context.locate(text, parts)
        counts = Counter(pages=1)
        for j, label in enumerate(code):
            finding = page.findings[j]
            counter = label in "反争"
            counts.update(counter=counter, miss=counter and not finding.counter,
                          false_counter=not counter and finding.counter,
                          unresolved=label == "争" and finding.direction != context.CONFLICT,
                          scope_error=label == "停" and not page.problem)
        variants = []
        for indices in ((0,), (1,), (0, 1)):
            valid = all(code[i] == "支" for i in indices)
            before, after = bool(old and old.supports(indices)), page.supports(indices)
            counts.update(n=1, valid=valid, invalid=not valid,
                          old_wrong=not valid and before, wrong=not valid and after,
                          old_held=valid and not before, held=valid and not after,
                          lost=valid and before and not after, recovered=valid and not before and after)
            variants.append(dict(indices=indices, valid=valid, before=before, after=after))
        totals.update(counts)
        by_kind[kind].update(counts)
        details.append(dict(claim=claim, kind=kind, truth=code, page=asdict(page), variants=variants))
    passed = (totals["n"] == 288 and not any(totals[k] for k in
              ("wrong", "lost", "miss", "false_counter", "unresolved", "scope_error"))
              and totals["old_held"] > totals["held"] and not by_kind["full"]["held"])
    return dict(totals=totals, by_kind=by_kind, qualifies=passed, details=details)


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


def target(code):
    if "争" in code or "停" in code:
        return None
    return "反驳" if "反" in code else "支持" if code == "支支" else "不足"


def evaluate(report, truth):
    expected = tuple(map(target, truth))
    eligible = None not in expected
    prior = report.baseline if report else None
    raw = prior.original if prior else None
    prediction = raw.prediction if raw else None
    old_alerts = raw.alerts if raw else (False, False)
    alerts = report.alerts if report else (False, False)
    proposal = bool(report and report.status in review.PROPOSALS)
    counts = Counter(n=1, scored=eligible, deferred=not eligible, failed=report is None,
                     exact=eligible and prediction == expected, full=bool(report and report.status == handoff.FULL),
                     extra=not report or report.status != handoff.FULL,
                     old_extra=not prior or prior.status != handoff.FULL,
                     promoted=proposal and prior.status not in review.PROPOSALS,
                     unsafe=proposal and (not eligible or "反驳" in expected or "支持" not in expected
                                          or prediction != expected or report.status == handoff.LINK))
    for i, code in enumerate(truth):
        counter = "反" in code or "争" in code
        counts.update(counter=counter, old_miss=counter and not old_alerts[i], miss=counter and not alerts[i],
                      old_false=not counter and old_alerts[i], false=not counter and alerts[i],
                      lost_alert=old_alerts[i] and not alerts[i])
        if not report:
            continue
        for j in report.requested[i]:
            valid = code[j] == "支"
            old = prior.pages[i]
            before = bool(old and old.supports((j,)))
            after = report.pages[i].supports((j,))
            counts.update(requested=1, valid=valid, invalid=not valid, old_found=valid and before,
                          found=valid and after, lost=valid and before and not after,
                          old_wrong=not valid and before, wrong=not valid and after,
                          unsafe_item=not valid and proposal)
    return counts


def qualifies(total):
    return (total["n"] == 192 and total["scored"] == 120 and total["found"] > total["old_found"]
            and total["false"] <= total["old_false"] and not any(total[k] for k in (
                "errors", "failed", "lost", "wrong", "miss", "lost_alert", "promoted", "unsafe", "unsafe_item")))


def summarize(group, marks):
    total, kinds, details = Counter(), defaultdict(Counter), []
    for key, (p, report, rows) in group.items():
        truth = tuple(marks[p.claim, text][1] for text in p.texts)
        counts = evaluate(report, truth)
        counts.update(calls=len(rows), errors=sum("error" in r for r in rows.values()),
                      tokens=sum(r.get("tokens", 0) for r in rows.values()))
        if p.swap == 0 and counts["scored"]:
            other = group[p.key, 1][1]
            if report and other:
                counts.update(pairs=1, changed=report.baseline.original.prediction != other.baseline.original.prediction[::-1])
        total.update(counts)
        kinds[p.kind].update(counts)
        details.append(dict(key=p.key, family=p.family, swap=p.swap, kind=p.kind, truth=truth,
                            counts=counts, roles=list(rows), report=asdict(report) if report else None,
                            ms=round(sum(row["ms"] for row in rows.values()), 3)))
    total["ms"] = round(sum(d["ms"] for d in details), 2)
    return dict(totals=total, by_kind=kinds, qualifies=qualifies(total), details=details)


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    checks = citations(marks)
    models = {name: summarize(group, marks) for name, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, citations=checks, models=models,
                expand=checks["qualifies"] and all(m["qualifies"] for m in models.values()),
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
    for name, data in (("citations", result["citations"]), *result["models"].items()):
        print(name, json.dumps({k: v for k, v in data.items() if k not in ("details", "by_kind")}, ensure_ascii=False))
    print("expand", result["expand"])
