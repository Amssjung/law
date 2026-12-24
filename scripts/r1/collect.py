"""同模型三轮固定题。回环访问合成样本，记录最少的可复算字段。"""
import argparse
import hashlib
import json
import time
from pathlib import Path

from scripts.ai0 import local, model
from scripts.r1.corpus import DATA, ROUNDS, corpus


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sources():
    return {p.name: digest(p) for p in (DATA, Path(__file__).with_name("corpus.py"), Path(__file__),
                                        Path(model.__file__), Path(local.__file__))}


def observe(claim, texts):
    pages = dict(zip("AB", texts))
    start = time.perf_counter()
    try:
        answer, stats = local.generate(model.RULE + json.dumps([claim, pages], ensure_ascii=False), model.SCHEMA)
        if not isinstance(answer, dict) or not all(type(answer.get(k)) is str for k in ("label", "A", "B")):
            raise ValueError("结构错误")
        check = model.validate(answer, pages)
        return {**check, "exact": all(answer[k] == pages[k] for k in check["refs"]), **stats}
    except (ValueError, OSError, KeyError, TypeError) as exc:
        return dict(error=type(exc).__name__, valid=False, ms=round(1000 * (time.perf_counter() - start), 2))


def model_id():
    return next(m["digest"] for m in local.api("tags")["models"] if m["name"] == local.MODEL)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    probes = corpus()
    header = dict(files=sources(), model=model_id(), name=local.MODEL, options=local.OPTIONS,
                  rounds=ROUNDS, planned=ROUNDS * len(probes), think=False)
    with args.output.open("x", encoding="utf-8") as log:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=log, flush=True)

        write(header)
        for run in range(1, ROUNDS + 1):
            for key in sorted(probes):
                probe = probes[key]
                write(dict(run=run, key=key, **observe(probe.claim, probe.texts)))
            if model_id() != header["model"] or sources() != header["files"]:
                raise RuntimeError("评测期间版本发生变化")
            print("completed", run * len(probes), flush=True)
        write(dict(complete=True))


if __name__ == "__main__":
    main()
