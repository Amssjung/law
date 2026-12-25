"""仅向本机回环服务发送冻结的虚构短句。每个分块单独新建，完成标记只在复核版本后追加。"""
import argparse
import json
from pathlib import Path
from time import perf_counter

from scripts.ai0 import local
from scripts.r3 import bench
from scripts.r10.collect import SCHEMAS, unique_pairs
from scripts.r14 import experiment as exp


def require_model(name):
    if bench.header(name, "position")["model"] != exp.WEIGHTS[name]:
        raise RuntimeError("拒绝未核对的本地权重")


def observe(name, prompt, method):
    schema = SCHEMAS[method]
    start = perf_counter()
    try:
        reply = local.api("generate", dict(model=name, prompt=prompt, options=local.OPTIONS,
                                           format=schema, think=False, stream=False))
        if (not isinstance(reply, dict) or reply.get("model") != name
                or reply.get("remote_host") or reply.get("remote_model")):
            raise RuntimeError("响应身份与本机权重不符")
        if (reply.get("done") is not True or reply.get("done_reason") != "stop"
                or reply.get("error") or reply.get("tool_calls") or not isinstance(reply.get("response"), str)):
            raise ValueError
        answer = json.loads(reply["response"], object_pairs_hook=unique_pairs)
        if (not isinstance(answer, dict) or set(answer) != set(schema["required"])
                or any(v not in schema["properties"][k]["enum"] for k, v in answer.items())):
            raise ValueError
        if any(type(reply.get(k)) is not int or reply[k] < 0
               for k in ("prompt_eval_count", "eval_count", "load_duration")):
            raise ValueError
        result = dict(answer=answer, tokens=reply["prompt_eval_count"], output=reply["eval_count"],
                      load_ms=round(reply["load_duration"] / 1e6, 3))
    except (ValueError, RecursionError, TypeError):
        result = dict(error="invalid")
    except OSError:
        result = dict(error="connection")
    return dict(**result, ms=round(1000 * (perf_counter() - start), 3))


def sample(name):
    rows = [r for r in local.api("ps")["models"] if r.get("name") == name]
    if rows and (len(rows) != 1 or rows[0].get("digest") != exp.WEIGHTS[name]
                 or rows[0].get("remote_host") or rows[0].get("remote_model")):
        raise RuntimeError("驻留模型身份不符")
    return dict(card_mib=bench.gpu(), resident_bytes=rows[0].get("size_vram") if rows else None)


def freeze(folder):
    meta = exp.header()
    for name in exp.WEIGHTS:
        require_model(name)
    for half in (0, 1):
        if len(list(exp.requests(half))) != 512:
            raise ValueError("分块条数不符")
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(meta, out, ensure_ascii=False, indent=2)
    print("frozen", exp.EXPECTED, "planned", meta["planned"], flush=True)


def check(folder):
    meta = exp.header()
    actual = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if json.dumps(actual, sort_keys=True) != json.dumps(meta, sort_keys=True):
        raise ValueError("采集来源或参数与冻结清单不符")
    return meta


def run(folder, block):
    meta = check(folder)
    name, half = exp.BLOCKS[block]
    require_model(name)
    with (folder / f"block-{block}.jsonl").open("x", encoding="utf-8") as out:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

        write(dict(block=block, model=name, digest=exp.WEIGHTS[name],
                   manifest=exp.digest(json.dumps(meta, sort_keys=True))))
        for i, (fields, prompt) in enumerate(exp.requests(half), 1):
            if bench.identity(name) != exp.WEIGHTS[name]:
                raise RuntimeError("模型清单变化")
            row = observe(name, prompt, fields["method"])
            if i % meta["sample_every"] == 0:
                row["sample"] = sample(name)
            write(dict(**fields, **row))
            if i % 64 == 0:
                print("block", block, name, i, "/512", flush=True)
        require_model(name)
        check(folder)
        write({"complete": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("freeze", "0", "1", "2", "3", "all"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.folder)
    else:
        for index in range(4) if args.action == "all" else (int(args.action),):
            run(args.folder, index)
