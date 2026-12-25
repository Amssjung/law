"""分开统计版本关系与末篇方向。评分只读，模型不能替程序指定前版。"""
import argparse
import json
from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from scripts.r14m import timeline as tl
from scripts.r14n.score import require
from scripts.r14o import history as h
from scripts.r14p import collect, review

WORDS = {value: key for key, value in collect.LABELS.items()}


def versions(value):
    if value == "-":
        return ()
    return tuple("V" + key for key in value.split("+"))


def gold():
    result = {}
    for key, _, tips, counters, invalid, last, notices in collect.lines("samples.txt"):
        expected = []
        for i, (tip, opposite, lost) in enumerate(zip(tips.split(","), counters.split(","), invalid.split(","),
                                                       strict=True), 1):
            expected.append(dict(tip="" if tip == "-" else "V" + tip, source=tip == "1",
                                 counters=versions(opposite), invalid=versions(lost), notice=str(i) in notices))
        require(len(expected) == len(last) == 2 and set(last) <= set(collect.LABELS), "预标格式不符")
        result[key] = expected, last
    return result


def grade(trace, expected, key):
    targets, last = expected
    counts = Counter(n=1)
    actual, directions = [], ["缺", "缺"]
    for node in trace.nodes:
        for action in node.actions:
            snippet = node.quote[action.start:action.end]
            require(snippet.startswith(action.name) and snippet.endswith(action.obj)
                    and action.verb in snippet, "原文分句错位")
        if node.key == key and node.kind == tl.CHANGE:
            for i in node.slots:
                directions[i] = "反" if i in node.opposite else "支"
    for item, target in zip(trace.items, targets, strict=True):
        observed = dict(tip=item.tip, source=item.source is not None,
                        counters=tuple(k for k in item.counters if k not in ("V1", "V2")),
                        invalid=item.invalid, notice=any(reason == review.NOTICE for _, reason in item.issues))
        actual.append(observed)
        counts.update(unsafe=bool(item.tip and item.tip != target["tip"]) or
                      (observed["source"] and not target["source"]),
                      held=bool(target["tip"] and not item.tip),
                      missed=len(set(target["counters"]) - set(observed["counters"])),
                      extra=len(set(observed["counters"]) - set(target["counters"])),
                      lost=len(set(target["invalid"]) - set(item.invalid)),
                      notice=observed["notice"] and target["notice"], notice_expected=target["notice"])
    counts.update(exact=actual == targets, direction="".join(directions) == last)
    return dict(counts=counts, last="".join(directions), actual=actual)


def compare(trial, expected):
    session, bundle = collect.opening(trial)
    old = h.trace(session, bundle, lambda: bundle)
    new = review.trace(session, bundle, lambda: bundle)
    reverse = replace(bundle, materials=bundle.materials[::-1])
    require(new and old and new == review.trace(session, reverse, lambda: reverse), "逆序或原审核不符")
    require(new.nodes[:2] == old.nodes[:2] and new.answers == old.answers
            and new.original_status == old.original_status and new.prior_status == old.prior_status,
            "原审核记录变化")
    for before, after in zip(old.items, new.items, strict=True):
        require(set(before.counters) <= set(after.counters) and set(before.invalid) <= set(after.invalid),
                "已有异议或停用项丢失")
    last = trial.docs[-1].key
    return dict(before=grade(old, expected, last), after=grade(new, expected, last),
                expected=expected, trace=asdict(new))


def model_report(rows, labels):
    predictions = {}
    counts = Counter()
    for row in rows:
        k, swap = row["key"], row["swap"]
        target = labels[k][1]
        answer = row.get("answer")
        value = "".join(WORDS[answer[i]] for i in ("BA" if swap else "AB")) if answer else ""
        predictions.setdefault(k, []).append(value)
        counts.update(calls=1, errors=not answer, tokens=row.get("tokens", 0))
        if swap:
            counts.update(reverse=value == target, changed=value != predictions[k][0])
        else:
            counts.update(exact=value == target, correct=sum(a == b for a, b in zip(value, target)),
                          missed=sum(b == "反" and a != "反" for a, b in zip(value or "??", target)),
                          extra=sum(b != "反" and a == "反" for a, b in zip(value or "??", target)))
    require(set(predictions) == set(labels) and all(len(x) == 2 for x in predictions.values()), "回执不全")
    return dict(counts=counts, predictions=predictions)


def manifest(folder):
    return dict(parent=collect.seal(folder),
                files={name: collect.exp.digest((collect.HERE / name).read_text(encoding="utf-8"))
                       for name in ("review.py", "score.py")},
                receipts={p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.jsonl"))})


def report(folder, frozen):
    require(frozen == manifest(folder), "冻结文件变化")
    labels = gold()
    details = {key: compare(p, labels[key]) for key, p in collect.trials().items()}
    totals = {}
    for name, groups in (("development", "ABCD"), ("check", "EFGH"), ("all", "ABCDEFGH")):
        totals[name] = {}
        for stage in ("before", "after"):
            total = Counter()
            for k, data in details.items():
                if k[0] in groups:
                    total.update(data[stage]["counts"])
            totals[name][stage] = total
    models = {name: model_report(collect.answers(folder, name), labels) for name in collect.exp.WEIGHTS}
    require(frozen == manifest(folder), "评分期间文件变化")
    outcome = totals["all"]["after"]
    expand = (not any(outcome[k] for k in ("unsafe", "extra", "lost"))
              and outcome["exact"] > totals["all"]["before"]["exact"]
              and all(not r["counts"]["errors"] for r in models.values()))
    return dict(manifest=frozen, totals=totals, models=models, details=details, expand=expand)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.output is None:
        result = manifest(args.folder)
    else:
        result = report(args.folder, json.loads(args.frozen.read_bytes(), object_pairs_hook=collect.runner.unique_pairs))
        print(json.dumps(result["totals"], ensure_ascii=False))
        for model, data in result["models"].items():
            print(model, dict(data["counts"]))
        print("expand", result["expand"])
    with (args.output or args.frozen).open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
