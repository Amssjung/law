"""R3 双因素实验。只发固定合成题，不读取应用配置，不加载业务数据。"""
import argparse
import json
import re
import subprocess
from pathlib import Path
from time import perf_counter

from scripts.ai0 import local, model
from scripts.r1.collect import digest, sources
from scripts.r1.corpus import ROUNDS, corpus

MODELS = {"qwen3:8b": "500a1f067a9f", "qwen3:14b": "bdbd181c33f2"}
FORMATS = ("quote", "position")
POSITION_RULE = model.RULE.replace("逐字复制决定性材料的完整原句，未用字段填空串",
                                   "填写决定性材料的位置 A 或 B，两句填 AB，未用时填空串").replace(
                                       "在对应字段", "在 refs 字段").replace("两字段留空", "refs 留空")
POSITION_SCHEMA = {
    "type": "object",
    "properties": {"label": model.SCHEMA["properties"]["label"],
                   "refs": {"type": "string", "enum": ["", "A", "B", "AB"]}},
    "required": ["label", "refs"], "additionalProperties": False,
}


def identity(name):
    prefix = MODELS[name]
    rows = [r for r in local.api("tags")["models"] if r.get("name") == name]
    if len(rows) != 1:
        raise RuntimeError("缺少唯一的本地权重")
    row = rows[0]
    value = row["digest"]
    if (not re.fullmatch(prefix + "[a-f0-9]{52}", value) or row.get("remote_host") or row.get("remote_model")
            or row["details"]["quantization_level"] != "Q4_K_M"):
        raise RuntimeError("模型清单不符")
    return value


def header(name, mode):
    fingerprint = identity(name)
    info = local.api("show", {"model": name})
    if (info.get("remote_host") or info.get("remote_model") or "completion" not in info.get("capabilities", [])
            or info.get("model_info", {}).get("general.parameter_count", 0) <= 0):
        raise RuntimeError("只允许本机生成权重")
    return dict(name=name, model=fingerprint, mode=mode, runner=digest(__file__), files=sources(),
                options=local.OPTIONS, rounds=ROUNDS, planned=len(corpus()) * ROUNDS, think=False)


def classify(answer, pages, mode):
    if not isinstance(answer, dict) or not all(isinstance(v, str) for v in answer.values()):
        raise ValueError
    if mode == "position":
        # 原文由程序根据位置取回。不得将它统计为模型逐字复制成功。
        if set(answer) != {"label", "refs"} or answer["refs"] not in ("", "A", "B", "AB"):
            raise ValueError
        answer = {"label": answer["label"], **{k: v if k in answer["refs"] else "" for k, v in pages.items()}}
    check = model.validate(answer, pages)
    return {**check, "exact": all(answer[k] == pages[k] for k in check["refs"])}


def observe(name, mode, claim, texts):
    pages = dict(zip("AB", texts, strict=True))
    rule, schema = (model.RULE, model.SCHEMA) if mode == "quote" else (POSITION_RULE, POSITION_SCHEMA)
    prompt = rule + json.dumps([claim, pages], ensure_ascii=False)
    start = perf_counter()
    try:
        data = local.api("generate", dict(model=name, prompt=prompt, options=local.OPTIONS,
                                          format=schema, think=False, stream=False))
        ms = round(1000 * (perf_counter() - start), 2)
        if data.get("model") != name or data.get("remote_host") or data.get("remote_model"):
            raise RuntimeError("模型响应身份不符")
        if (data.get("done_reason") != "stop" or data.get("done") is not True
                or data.get("tool_calls") or data.get("error")):
            raise ValueError
        return dict(**classify(json.loads(data["response"]), pages, mode), ms=ms,
                    tokens=data["prompt_eval_count"], output=data["eval_count"],
                    load_ms=round(data.get("load_duration", 0) / 1e6, 2))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return dict(error="OSError" if isinstance(exc, OSError) else "ValueError",
                    valid=False, ms=round(1000 * (perf_counter() - start), 2))


def gpu():
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                capture_output=True, check=True, timeout=4)
        return int(result.stdout.strip())
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def run(name, mode, output):
    probes = corpus()
    meta = header(name, mode)
    with output.open("x", encoding="utf-8") as log:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=log, flush=True)

        write(meta)
        for n in range(1, ROUNDS + 1):
            for i, key in enumerate(sorted(probes)):
                if identity(name) != meta["model"]:
                    raise RuntimeError("清单变更")
                probe = probes[key]
                row = observe(name, mode, probe.claim, probe.texts)
                if i % 10 == 0:
                    print(name, mode, n, i + 1, "gpu_mib", gpu(), flush=True)
                write(dict(run=n, key=key, **row))
            if header(name, mode) != meta:
                raise RuntimeError("来源、权重或参数变更")
        write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=MODELS)
    parser.add_argument("mode", choices=FORMATS)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.name, args.mode, args.output)
