"""固定回环、固定权重，仅发送本目录及 R1 的虚构短句。"""
import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from scripts.ai0 import local
from scripts.r3 import bench, compare
from scripts.r10 import cases, semantics

ROOT = Path(__file__).resolve().parents[2]
SOURCES = (
    "apps/practice/amount_mentions.py", "apps/practice/evidence_review.py",
    "apps/practice/payment_pair.py", "apps/practice/reading_rules.py",
    "scripts/ai0/local.py", "scripts/ai0/model.py", "scripts/r1/cases.txt", "scripts/r1/corpus.py",
    "scripts/r1/score.py", "scripts/r3/bench.py", "scripts/r3/compare.py",
    "scripts/r10/compare.py", "scripts/r10/semantics.py", "scripts/r10/cases.py", "scripts/r10/collect.py", "scripts/r10/score.py",
)


PAGE_SCHEMA = {
    "type": "object",
    "properties": {key: {"type": "string", "enum": ["支持", "反驳", "不足"]} for key in "AB"},
    "required": ["A", "B"], "additionalProperties": False,
}
SCHEMAS = {"joint": bench.POSITION_SCHEMA, "pages": PAGE_SCHEMA}


def plan(split):
    for probe, swap, reverse in cases.trials(split):
        for mode in semantics.MODES[::(-1 if reverse else 1)]:
            yield probe, swap, mode


def header(split, method="joint"):
    files = {name: sha256((ROOT / name).read_text(encoding="utf-8").encode()).hexdigest() for name in SOURCES}
    if split == "holdout":
        files["scripts/r10/holdout.txt"] = cases.EXPECTED
    return dict(split=split, name=local.MODEL, model=compare.WEIGHTS[local.MODEL],
                options=local.OPTIONS, think=False, method=method, schema=SCHEMAS[method],
                planned=sum(1 for _ in plan(split)), files=files)


def require_local():
    if bench.header(local.MODEL, "position")["model"] != compare.WEIGHTS[local.MODEL]:
        raise RuntimeError("本机模型摘要不符")


def unique_pairs(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("模型返回重复字段")
    return dict(pairs)


def observe(prompt, method="joint"):
    schema = SCHEMAS[method]
    start = perf_counter()
    try:
        data = local.api("generate", dict(model=local.MODEL, prompt=prompt, options=local.OPTIONS,
                                          format=schema, think=False, stream=False))
        if (not isinstance(data, dict) or data.get("model") != local.MODEL
                or data.get("remote_host") or data.get("remote_model")):
            raise RuntimeError("本机模型身份变化")
        if (data.get("done") is not True or data.get("done_reason") != "stop" or data.get("tool_calls")
                or data.get("error") or not isinstance(data.get("response"), str)):
            raise ValueError
        answer = json.loads(data["response"], object_pairs_hook=unique_pairs)
        if (not isinstance(answer, dict) or set(answer) != set(schema["required"])
                or any(value not in schema["properties"][key]["enum"]
                       for key, value in answer.items())):
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        answer = {"error": "invalid"}
    except OSError:
        answer = {"error": "connection"}
    return dict(**answer, ms=round((perf_counter() - start) * 1000, 2))


def run(split, output, method):
    meta = header(split, method)
    require_local()
    with output.open("x", encoding="utf-8") as log:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=log, flush=True)

        write(meta)
        for n, (probe, swap, mode) in enumerate(plan(split), 1):
            if bench.identity(local.MODEL) != meta["model"]:
                raise RuntimeError("本机权重变化")
            prompt = semantics.prompt(probe.claim, probe.texts, mode, method)
            write(dict(key=probe.key, swap=swap, mode=mode, **observe(prompt, method)))
            if n % 32 == 0:
                print(f"{split} {n}/{meta['planned']}", flush=True)
        require_local()
        if header(split, method) != meta:
            raise RuntimeError("采集期间来源或参数变化")
        write({"complete": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=cases.SPLITS)
    parser.add_argument("method", choices=semantics.METHODS)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.split, args.output, args.method)
