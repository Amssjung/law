"""按原文位置评估完整核对、反证线索与跨项误用。预标只在评分时读取。"""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.r10.cases import Question
from scripts.r10.score import merge
from scripts.r14 import read, score as paired
from scripts.r14a import score as split
from scripts.r14b import score as previous
from scripts.r14c import collect, review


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
            trial, answers = groups[model].setdefault((p.key, p.swap), (p, {}))
            if trial != p or not isinstance(row, dict) or type(row.get("slot")) is not int or row["slot"] in answers:
                raise ValueError("重复或错配的子项")
            answers[row["slot"]] = read.validate(row, fields, False)
    expected = {(p.key, p.swap) for half in collect.trials() for p in half}
    if (set(groups) != set(collect.exp.WEIGHTS) or any(set(g) != expected for g in groups.values())
            or any(set(a) != {0, 1, 2} for g in groups.values() for _, a in g.values())):
        raise ValueError("模型、案组或子项不全")
    return groups, hashes


def gold():
    marks = {}
    for line in collect.DATA.read_text(encoding="utf-8").splitlines()[1:]:
        _, _, _, _, yes, no, second, *weak = line.split("|")
        marks[yes] = ("支持", "反驳", "不足")
        marks[no] = ("反驳", "支持", "不足")
        marks[second] = ("不足", "不足", "支持")
        for text in weak:
            marks[text] = ("不足",) * 3
    return marks


def view(p, claims, answers):
    # 所有输入已由冻结清单绑定。这是对虚构材料的授权模拟，不读取业务账号。
    case = str(p.family)
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    readings = tuple(review.Reading(frame, c, None if "error" in a else (a["A"], a["B"]))
                     for c, a in zip(claims, answers, strict=True))
    return review.review(frame, claims, readings, lambda _: review.Access(True, True))


def flags(probe, answer, item):
    truth = previous.expected(probe)
    counts, _ = previous.assess(probe, answer)
    exact = counts["exact"]
    signals = {e.page for e in item.evidence if e.counter_signal}
    counters = {k for k, value in zip("AB", truth) if value == "反驳"}
    counts.update(mapped_correct=item.mapped and exact, mapped_wrong=item.mapped and not exact,
                  mapped_held_correct=not item.mapped and exact,
                  recovered=counts["target_held_correct"] and item.mapped,
                  lost=counts["target_correct"] and not item.mapped,
                  wrong_support=item.status == "有依据" and not exact,
                  counter_pages=len(counters), missed_signal=len(counters - signals),
                  extra_signal=len(signals - counters),
                  partial_evidence=not item.mapped and any(e.agreed and e.checked != "不足" for e in item.evidence))
    return counts


def dual(p, answers, marks):
    # 反向提问只做对照，不能并入双事项视图。
    bundle = view(p, (p.claims[0], p.claims[2]), (answers[0], answers[2]))
    inverse = view(p, (p.claims[1],), (answers[1],))
    first, second = bundle.items
    items = (first, inverse.items[0], second)
    counts = []
    for slot, item in enumerate(items):
        truth = tuple(marks[t][slot] for t in p.texts)
        probe = Question(p.key, p.family, "r14c", p.group, item.claim, p.texts, *merge(*truth), truth[0])
        counts.append(flags(probe, answers[slot], item))
    opposite = {"支持": "反驳", "反驳": "支持", "不足": "不足"}
    pair = dict(n=1, inverse_consistent=all(opposite.get(answers[0].get(k)) == answers[1].get(k)
                                          and k in answers[1] for k in "AB"),
                inverse_both_correct=counts[0]["exact"] and counts[1]["exact"],
                first_exact=counts[0]["exact"], negative_exact=counts[1]["exact"],
                second_exact=counts[2]["exact"], both_mapped=first.mapped and second.mapped,
                first_supported=first.status == "有依据", second_supported=second.status == "有依据",
                counter_visible=any(e.counter_signal for e in first.evidence),
                partial_kept=first.status == "有依据" and second.status != "有依据",
                separate=bundle.status == "逐项有依据，待核关联")
    return counts, pair, bundle, inverse


def describe(group):
    marks = gold()
    totals, kinds, states, pairs = Counter(), defaultdict(Counter), Counter(), Counter()
    sampled, before, after, views = {}, {}, {}, []
    for key, (p, answers) in group.items():
        counts, pair, bundle, inverse = dual(p, answers, marks)
        pairs.update(pair)
        kinds[p.kind].update(pair)
        for slot, item in enumerate((bundle.items[0], inverse.items[0], bundle.items[1])):
            row = counts[slot]
            totals.update(row)
            states[item.status] += 1
            sampled[key, slot] = p, None, None
            for dest, prefix in ((before, "target"), (after, "mapped")):
                dest[key, slot] = {k: row[prefix + "_" + k] for k in ("correct", "wrong")}
        views.append(dict(family=p.family, key=p.key, swap=p.swap, kind=p.kind,
                          main=asdict(bundle), reverse=asdict(inverse), scores=counts))
    draws = paired.resamples(sampled)
    delta = {k: paired.difference(sampled, before, after, k, draws) for k in ("correct", "wrong")}
    return dict(totals=totals, pairs=pairs, kinds=kinds, states=states, delta=delta, views=views)


def replay(group):
    totals, by_group = Counter(), defaultdict(Counter)
    for p, answer, _ in group.values():
        item, = view(p, (p.claim,), (answer,)).items
        row = flags(p, answer, item)
        totals.update(row)
        by_group[p.group].update(row)
    return dict(totals=totals, groups=by_group)


def replay_parts(group):
    totals, marks = Counter(), split.gold()
    for p, rows in group.values():
        claims = split.claims.split_claim(p.claim)
        answers = [r.get("answer", {"error": "failure"}) for r in rows]
        report = view(p, claims, answers)
        for slot, item in enumerate(report.items, 1):
            truth = [marks[t][slot] for t in p.texts]
            exact = [e.reported for e in item.evidence] == truth
            totals.update(n=1, exact=exact, mapped_correct=exact and item.mapped, mapped_wrong=not exact and item.mapped,
                          supported=item.status == "有依据", wrong_support=item.status == "有依据" and not exact)
    return totals


def report(folder, r14=None, r14a=None, r14b=None):
    groups, hashes = inputs(folder)
    result = dict(hashes=hashes, models={m: describe(g) for m, g in groups.items()})
    if r14:
        old, result["r14_hashes"] = read.read(r14)
        result["r14"] = {m + "/" + mode: replay(g) for (m, method, mode), g in old.items() if method == "pages"}
    if r14a:
        old, result["r14a_hashes"] = split.inputs(r14a)
        result["r14a"] = {m: replay_parts(g) for (m, length, mode), g in old.items()
                          if (length, mode) == ("full", "split")}
    if r14b:
        old, result["r14b_hashes"] = previous.inputs(r14b)
        result["r14b"] = {m: replay(g) for m, g in old.items()}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    for name in ("r14", "r14a", "r14b"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    data = report(args.folder, args.r14, args.r14a, args.r14b)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    for model, summary in data["models"].items():
        print(model, dict(summary["totals"]), summary["delta"])
