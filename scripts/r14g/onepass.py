"""看过主结果后追加的同题探索。只加整句判定说明，不向模型提供程序拆分或其他回答。"""
import argparse
import json
from pathlib import Path

from scripts.r14g import collect as base

NOTE = """命题有两件事。请在每一段内分别核对两件事，再只给该段一个整体判断。
本段明确否定其中一件就选反驳，即使另一件为真。只有本段独自证明两件事才选支持。其余一律选不足。
例如命题“已取包裹且未交回钥匙”，A 只写已取包裹，B 只写未交回钥匙，则 A、B 都选不足。
不得把另一段用于补齐本段，不得把未提到当作明确否定。每件事的否定词只作用于该件事。
"""


def plan(half):
    for p, fields, prompt in base.plan(half):
        if fields["role"] != "whole":
            continue
        text = NOTE + prompt
        if len(text.encode()) > base.recheck.semantics.LIMIT:
            raise ValueError("单次提示超长")
        yield p, dict(fields, role="onepass", prompt_sha256=base.exp.digest(text)), text


def manifest(folder):
    return dict(main=base.verify(folder), source=base.exp.digest(Path(__file__).read_text(encoding="utf-8")),
                planned=336)


def verify(folder, out):
    saved = json.loads((out / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=base.runner.unique_pairs)
    if json.dumps(saved, sort_keys=True) != json.dumps(manifest(folder), sort_keys=True):
        raise ValueError("补充实验清单不符")
    return base.exp.digest(json.dumps(saved, sort_keys=True))


def run(folder, out):
    meta = manifest(folder)
    out.mkdir(exist_ok=False)
    with (out / "manifest.json").open("x", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("frozen", verify(folder, out), "planned", meta["planned"], flush=True)
    for index, (model, half) in enumerate(base.exp.BLOCKS):
        seal = verify(folder, out)
        base.runner.require_model(model)
        with (out / f"block-{index}.jsonl").open("x", encoding="utf-8") as f:
            def write(row):
                print(json.dumps(row, ensure_ascii=False), file=f, flush=True)

            write(dict(manifest=seal, block=index, model=model))
            for i, (p, fields, text) in enumerate(plan(half), 1):
                task = base.task_for(p, model)
                if not base.recheck.permitted(task, lambda: (task, base.review.Access(True, True))):
                    raise ValueError("补充任务未获准")
                if base.runner.bench.identity(model) != base.exp.WEIGHTS[model]:
                    raise RuntimeError("本机权重变化")
                write(dict(**fields, **base.runner.observe(model, text, "pages")))
                if i % 42 == 0:
                    print("block", index, model, i, "/ 84", flush=True)
            base.runner.require_model(model)
            verify(folder, out)
            write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.folder, args.out)
