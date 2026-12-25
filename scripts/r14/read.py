"""离线核对分块与原计划。只接受严格的枚举回答或显式失败。"""
import json
import math
from collections import defaultdict
from hashlib import sha256

from scripts.r10 import score, semantics
from scripts.r10.collect import SCHEMAS, unique_pairs
from scripts.r14 import collect
from scripts.r14 import experiment as exp


def validate(row, fields, sampled):
    if (not isinstance(row, dict) or type(row.get("swap")) is not int
            or any(row.get(k) != v for k, v in fields.items())):
        raise ValueError("题号、次序、输入或提示摘要不符")
    expected = set(fields) | {"ms"}
    if type(row.get("ms")) not in (float, int) or not math.isfinite(row["ms"]) or row["ms"] < 0:
        raise ValueError("计时异常")
    if sampled:
        expected.add("sample")
        sample = row.get("sample")
        if (not isinstance(sample, dict) or set(sample) != {"card_mib", "resident_bytes"}
                or any(x is not None and (type(x) is not int or x < 0) for x in sample.values())):
            raise ValueError("资源采样缺失或异常")
    if set(row) == expected | {"error"} and row["error"] in ("connection", "invalid"):
        return {"error": row["error"]}
    if (set(row) != expected | {"answer", "tokens", "output", "load_ms"}
            or any(type(row[k]) is not int or row[k] < 0 for k in ("tokens", "output"))
            or type(row["load_ms"]) not in (float, int) or not math.isfinite(row["load_ms"])
            or row["load_ms"] < 0):
        raise ValueError("回答字段或资源记录异常")
    method = fields["method"]
    schema = SCHEMAS[method]
    answer = row["answer"]
    if (not isinstance(answer, dict) or set(answer) != set(schema["required"])
            or any(v not in schema["properties"][k]["enum"] for k, v in answer.items())):
        raise ValueError("评分只接受约定枚举")
    if method == "pages":
        label, refs = score.merge(answer["A"], answer["B"])
        return dict(**answer, label=label, refs=refs)
    return answer


def block(rows, index, meta):
    name, half = exp.BLOCKS[index]
    start = dict(block=index, model=name, digest=exp.WEIGHTS[name],
                 manifest=exp.digest(json.dumps(meta, sort_keys=True)))
    if (len(rows) != 514 or json.dumps(rows[0], sort_keys=True) != json.dumps(start, sort_keys=True)
            or json.dumps(rows[-1]) != '{"complete": true}'):
        raise ValueError("分块、摘要、条数或完成标记不符")
    for i, ((probe, fields), row) in enumerate(zip(exp.plan(half), rows[1:-1], strict=True), 1):
        prompt = semantics.prompt(probe.claim, probe.texts, fields["mode"], fields["method"])
        answer = validate(row, dict(**fields, prompt_sha256=exp.digest(prompt)), i % meta["sample_every"] == 0)
        yield (name, fields["method"], fields["mode"]), (probe.key, fields["swap"]), (probe, answer, row)


def read(folder):
    meta = collect.check(folder)
    samples = defaultdict(dict)
    inputs = {}
    paths = [folder / f"block-{i}.jsonl" for i in range(len(exp.BLOCKS))]
    if set(folder.glob("*.jsonl")) != set(paths):
        raise ValueError("请提供完整且唯一的四个分块")
    for i, path in enumerate(paths):
        raw = path.read_bytes()
        inputs[path.name] = sha256(raw).hexdigest()
        rows = [json.loads(line, object_pairs_hook=unique_pairs) for line in raw.decode().splitlines()]
        for config, key, entry in block(rows, i, meta):
            if key in samples[config]:
                raise ValueError("重复记录")
            samples[config][key] = entry
    expected = {(p.key, swap) for half in exp.trials() for p, swap in half}
    if len(samples) != 8 or any(set(group) != expected for group in samples.values()):
        raise ValueError("配对不完整")
    return samples, inputs
