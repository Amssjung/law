"""从原始请求回放。预标仅供此模块判分，不参与选路、建议或模型提示。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.r14 import read, score as paired
from scripts.r14g import handoff, score as prior
from scripts.r14i import attribution
from scripts.r14j import anchors
from scripts.r14k import collect, source, verification

NO_INCREASE = ("unrelated_error", "false_support", "miss", "alert_false", "changed", "extra", "calls")


def gold():
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, claim, _, _, full, variant, no, index, left, right, other, near, hard, special = line.split("|")
        codes = {"full": (full, "支支"), "variant": (variant, "支支"),
                 "counter": (no, "反支" if index == "1" else "支反"),
                 "left": (left, "支缺"), "right": (right, "缺支"), "other": (other, "缺缺"),
                 "near": (near, "缺缺"), "hard": (hard, special)}
        for kind, (text, code) in codes.items():
            parts = tuple({"支": "支持", "反": "反驳", "缺": "不足"}[m] for m in code)
            whole = "反驳" if "反" in code else "支持" if code == "支支" else "不足"
            marks[claim, text] = kind, whole, parts
    return marks


def citations(marks):
    """一条原文只有三个非空引用子集。比较时使用同一命题、同一引文、同一子集。"""
    totals, by_kind, details = Counter(), defaultdict(Counter), []
    for (claim, text), (kind, _, labels) in marks.items():
        parts = attribution.split(claim)
        page = source.locate(text, parts)
        for indices in ((0,), (1,), (0, 1)):
            valid = all(labels[i] == "支持" for i in indices)
            strict = anchors.anchored(text, tuple(parts[i] for i in indices))
            found = page is not None and page.supports(indices)
            counts = Counter(n=1, valid=valid, invalid=not valid, strict_held=valid and not strict,
                             held=valid and not found, strict_wrong=not valid and strict, wrong=not valid and found,
                             lost=valid and strict and not found, recovered=valid and not strict and found,
                             full=valid and len(indices) == 2,
                             full_held=valid and len(indices) == 2 and not found)
            totals.update(counts)
            by_kind[kind].update(counts)
            details.append(dict(claim=claim, text=text, kind=kind, indices=indices, valid=valid, strict=strict,
                                found=found, spans=asdict(page) if page else None))
    passed = (totals["n"] == 288 and totals["wrong"] == 0 and totals["held"] < totals["strict_held"]
              and not by_kind["full"]["full_held"] and by_kind["full"]["full"] == 12)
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


def evaluate(p, result, truth, roles, rows):
    guarded = isinstance(result, verification.Checked)
    raw = result.original if guarded else result
    guess = raw.prediction if raw else None
    status = result.status if result else "未完成"
    verdict = tuple(t[1] for t in truth)
    alerts = raw.alerts if raw and raw.alerts else (False, False)
    counts = prior.metrics(guess, verdict)
    counts.update(n=1, calls=len(roles), extra=status != handoff.FULL, full=status == handoff.FULL,
                  held=guarded and status == verification.HOLD,
                  strict_held=guarded and result.strict == verification.HOLD,
                  wrong_link=status == handoff.LINK, review="review" in roles,
                  changed_by_review=len(raw.changed) if raw else 0)
    mismatch = False
    for i, (kind, label, parts) in enumerate(truth):
        unrelated = kind in ("near", "other")
        counts.update(unrelated=unrelated, unrelated_error=unrelated and (not guess or guess[i] != "不足"),
                      counter=label == "反驳", alert_miss=label == "反驳" and not alerts[i],
                      alert_false=label != "反驳" and alerts[i])
        if raw and raw.items:
            mismatch |= any(item.evidence[i].reported == "支持" and parts[j] != "支持"
                            for j, item in enumerate(raw.items))
    counts.update(wrong_full=status == handoff.FULL and (
        mismatch or guess != verdict or "支持" not in verdict or "反驳" in verdict))
    counts.update(tokens=sum(rows[r].get("tokens", 0) for r in roles))
    return dict(counts=counts, prediction=guess, status=status, alerts=alerts, roles=roles,
                ms=round(sum(rows[r]["ms"] for r in roles), 3))


def qualifies(old, new, errors):
    return (not errors and old["n"] == new["n"] == 192 and not old["failed"] and not new["failed"]
            and new["exact"] > old["exact"] and all(new[k] <= old[k] for k in NO_INCREASE)
            and not new["alert_miss"] and not new["wrong_full"] and not new["wrong_link"])


def summarize(group, marks):
    totals = {m: Counter() for m in collect.MODES}
    by_kind = defaultdict(lambda: defaultdict(Counter))
    sample, cases = {}, {}
    for key, (p, results, calls, rows) in group.items():
        sample[key] = p, None, None
        truth = tuple(marks[p.claim, text] for text in p.texts)
        scores = {m: evaluate(p, results[m], truth, calls[m], rows) for m in collect.MODES}
        cases[key] = dict(key=p.key, swap=p.swap, family=p.family, kind=p.kind, truth=truth,
                          requests=len(rows), errors=sum("error" in row for row in rows.values()),
                          rerouted=calls["previous"] != calls["candidate"], strategies=scores,
                          reports={k: asdict(v) if v else None for k, v in results.items()})
    for mode, total in totals.items():
        for key, case in cases.items():
            result = case["strategies"][mode]
            counts = result["counts"].copy()
            if key[1] == 0:
                a, b = result["prediction"], cases[key[0], 1]["strategies"][mode]["prediction"]
                counts.update(pairs=1, changed=a is not None and b is not None and a != b[::-1])
            total.update(counts)
            by_kind[case["kind"]][mode].update(counts)
        total["ms"] = round(sum(c["strategies"][mode]["ms"] for c in cases.values()), 2)
    old, new = ({k: c["strategies"][m]["counts"] for k, c in cases.items()} for m in collect.MODES)
    delta = paired.difference(sample, old, new, "exact", paired.resamples(sample))
    errors = sum(c["errors"] for c in cases.values())
    return dict(totals=totals, by_kind=by_kind, delta=delta, requests=sum(c["requests"] for c in cases.values()),
                rerouted=sum(c["rerouted"] for c in cases.values()), errors=errors,
                qualifies=qualifies(totals["previous"], totals["candidate"], errors), details=list(cases.values()))


def report(folder):
    groups, hashes = inputs(folder)
    marks = gold()
    checks = citations(marks)
    models = {name: summarize(group, marks) for name, group in groups.items()}
    return dict(manifest=collect.verify(folder), hashes=hashes, citations=checks, models=models,
                expand=checks["qualifies"] and all(m["qualifies"] for m in models.values()),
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
    for name, data in (("citations", result["citations"]), *result["models"].items()):
        print(name, json.dumps({k: v for k, v in data.items() if k not in ("details", "by_kind")}, ensure_ascii=False))
    print("expand", result["expand"])
