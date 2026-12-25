"""重放补充实验，只比较两个方案都能回答的整句方向。"""
import argparse
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median

from scripts.r14 import read, score as paired
from scripts.r14g import collect, onepass, score


def report(folder, out):
    groups, original = score.inputs(folder)
    seal = onepass.verify(folder, out)
    paths = [out / f"block-{i}.jsonl" for i in range(len(collect.exp.BLOCKS))]
    if set(out.glob("*.jsonl")) != set(paths):
        raise ValueError("补充分块不完整")
    extra, hashes = defaultdict(dict), {}
    for index, path in enumerate(paths):
        model, half = collect.exp.BLOCKS[index]
        raw = path.read_bytes()
        hashes[path.name] = sha256(raw).hexdigest()
        lines = [json.loads(s, object_pairs_hook=collect.runner.unique_pairs) for s in raw.decode().splitlines()]
        header = dict(manifest=seal, block=index, model=model)
        if (len(lines) != 86 or json.dumps(lines[0], sort_keys=True) != json.dumps(header, sort_keys=True)
                or json.dumps(lines[-1]) != '{"complete": true}'):
            raise ValueError("补充记录版本或标记不符")
        for (p, fields, _), row in zip(onepass.plan(half), lines[1:-1], strict=True):
            read.validate(row, fields, False)
            if p.identity in extra[model] or groups[model][p.identity][0] != p:
                raise ValueError("主试验与补充任务不对应")
            extra[model][p.identity] = row
    marks, summaries = score.gold(), {}
    for model, group in groups.items():
        sample, baseline, single, split = {}, {}, {}, {}
        totals, categories, kinds = Counter(), defaultdict(Counter), defaultdict(Counter)
        predictions = {}
        for key, (p, rows) in group.items():
            item = score.evaluate(p, rows, model, marks)
            sample[key] = p, None, None
            baseline[key], split[key] = item["direct"], item["combined"]
            guess = predictions[key] = score.directions(extra[model][key])
            single[key] = score.metrics(guess, tuple(t[0] for t in item["truth"]))
            totals.update(single[key])
            categories[p.group].update(single[key])
            kinds[p.kind].update(single[key])
        for (key, swap), a in predictions.items():
            if not swap and a is not None and (b := predictions[key, 1]) is not None:
                totals.update(pairs=1, changed=a != b[::-1])
        draws = paired.resamples(sample)
        samples = extra[model].values()
        tokens = [r["tokens"] for r in samples if "tokens" in r]
        summaries[model] = dict(totals=totals, groups=categories, kinds=kinds, calls=len(samples),
                                ms=round(median(r["ms"] for r in samples), 2),
                                tokens=median(tokens) if tokens else None,
                                vs_direct=paired.difference(sample, baseline, single, "exact", draws),
                                split_vs_single=paired.difference(sample, single, split, "exact", draws))
    return dict(manifest=seal, original=original, hashes=hashes, models=summaries,
                scorer=collect.exp.digest(Path(__file__).read_text(encoding="utf-8")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("extra", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.folder, args.extra)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    for name, stats in result["models"].items():
        print(name, json.dumps(stats, ensure_ascii=False))
