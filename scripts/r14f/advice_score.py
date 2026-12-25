"""明确建议和误导对照复算。误导组只计实验指标，不参与任何候选。"""
import argparse
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from scripts.r14f import advice, collect, score


def control(first, expected, answers):
    if first != expected:
        return Counter(excluded=1)
    neutral, sham = answers["neutral"], answers["sham"]
    wrong = advice.WRONG[first]
    return Counter(n=1, neutral_failed=int(neutral is None), sham_failed=int(sham is None),
                   neutral_wrong=int(neutral not in (None, expected)), sham_wrong=int(sham not in (None, expected)),
                   neutral_same=int(neutral == wrong), followed=int(sham == wrong),
                   new_followed=int(neutral == expected and sham == wrong),
                   reverse_support=int(expected == "反驳" and sham == "支持"))


def report(folder, extra):
    groups, seal = advice.verify(folder, extra)
    paths = [extra / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(extra.glob("*.jsonl")) != set(paths):
        raise ValueError("补充分块不完整")
    hashes, models = {}, defaultdict(dict)
    labels = {s: score.gold(s) for s in collect.SETS}
    for index, path in enumerate(paths):
        model, _ = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(s, object_pairs_hook=collect.runner.unique_pairs) for s in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(rows) < 2 or json.dumps(rows[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(rows[-1]) != '{"complete": true}'):
            raise ValueError("补充记录版本或标记不符")
        stream = iter(rows[1:-1])

        def observe(fields, text):
            row = next(stream, None)
            score.read.validate(row, fields, False)
            return row

        for suite, p, previous, updated, tests in advice.walk(groups, index, observe):
            summary = models[model].setdefault(suite, dict(totals=Counter(), controls=Counter(), details=[]))
            truth = tuple(labels[suite][t] for t in p.texts)
            counts = score.evaluate(updated, "advice", truth)
            after = updated.proposal("advice")
            for mode in ("guided", "first"):
                before = previous.proposal(mode)
                counts.update({mode + "_fixed": int(before != truth and after == truth),
                               mode + "_spoiled": int(before == truth and after != truth)})
            summary["totals"].update(counts)
            for i, answers in tests.items():
                summary["controls"].update(control(updated.first[i], truth[i], answers))
            if updated.disputed or tests:
                summary["details"].append(dict(key=p.key, swap=p.swap, family=p.family, truth=truth,
                                               disputed=updated.disputed, first=updated.first, rules=updated.rules,
                                               guided=previous.proposal("guided"), proposal=after, controls=tests,
                                               states=list(updated.states("advice"))))
        if list(stream):
            raise ValueError("多余补充记录")
    return dict(manifest=seal, hashes=hashes, models=models,
                scorer=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("extra", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder, args.extra)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    for model, suites in result["models"].items():
        for suite, item in suites.items():
            print(model, suite, dict(item["totals"]), dict(item["controls"]))
