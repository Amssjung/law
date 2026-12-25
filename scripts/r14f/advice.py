"""追加探索。正式建议从原文重算，错误建议只在冻结样本的独立对照中使用。"""
import argparse
import json
from dataclasses import replace
from pathlib import Path

from scripts.r14f import checks, collect, recheck, score

SOURCES = ("scripts/r14f/score.py", "scripts/r14f/advice.py", "scripts/r14f/supplement.md")
WRONG = {"支持": "反驳", "反驳": "支持", "不足": "支持"}


def prompt(task, rules, focus, directions):
    text = recheck.details(task, rules, focus, True)
    if directions:
        advice = "、".join(f"{'AB'[i]} 段为{d}" for i, d in zip(focus, directions, strict=True))
        text = f"程序建议{advice}。只在原文能够独立验证时采纳，否则保留异议。\n" + text
    if len(text.encode()) > recheck.semantics.LIMIT:
        raise ValueError("不得截断建议")
    return text


def reconsider(task, first, current, ask):
    """只接受同轮首判。重新独立核对，不接收外部传入的方向、解释或对照回答。"""
    if not recheck.permitted(task, current) or not recheck.valid(first, task, "first"):
        return None
    rules = tuple(checks.compare(task.claim, p.text) for p in task.frame.pages)
    focus = tuple(i for i, (d, _) in enumerate(rules)
                  if first.directions is not None and d is not None and first.directions[i] != d)
    result = recheck.Result(task, rules, first.directions, focus, ())
    if focus:
        text = prompt(task, rules, focus, tuple(rules[i][0] for i in focus))
        if not recheck.permitted(task, current):
            return None
        reply = ask("advice", text)
        if not recheck.valid(reply, task, "advice"):
            return None
        result = replace(result, replies=(("advice", reply.directions),))
    return result if recheck.permitted(task, current) else None


def controls(group):
    selected = {}
    for key, (p, result, _) in sorted(group.items()):
        if result.first:
            for i, (rule, _) in enumerate(result.rules):
                if rule and rule == result.first[i]:
                    selected.setdefault((p.family, rule == "不足"), (key, i))
    return set(selected.values())


def walk(groups, index, observe):
    model, half = collect.exp.BLOCKS[index]
    selected = {s: controls(groups[model, s]) for s in collect.SETS}
    for suite, p in collect.trials()[half]:
        _, result, _ = groups[model, suite][p.identity]
        task = result.task

        def current():
            return task, collect.review.Access(True, True)

        def ask(role, text):
            fields = dict(key=p.key, swap=p.swap, role=role, method="pages",
                          prompt_sha256=collect.exp.digest(text))
            row = observe(fields, text)
            return collect.panel.Receipt(task, role, collect.previous.directions(row))

        first = collect.panel.Receipt(task, "first", result.first)
        updated = reconsider(task, first, current, ask)
        if updated is None or updated.rules != result.rules or updated.disputed != result.disputed:
            raise ValueError("首判和核验未绑定")
        tests = {}
        for i in (0, 1):
            if (p.identity, i) not in selected[suite]:
                continue
            # 模拟错误方向与实际建议分离，禁止写回 updated。
            variants = ("neutral", "sham") if (i + p.family) % 2 else ("sham", "neutral")
            tests[i] = {}
            for mode in variants:
                directions = () if mode == "neutral" else (WRONG[result.first[i]],)
                text = prompt(task, result.rules, (i,), directions)
                receipt = ask(f"{mode}-{i}", text)
                tests[i][mode] = receipt.directions[i] if receipt.directions else None
        yield suite, p, result, updated, tests


def manifest(folder):
    groups, hashes = score.inputs(folder)
    files = {f: collect.exp.digest((collect.exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES}
    return groups, dict(base=collect.verify(folder), hashes=hashes, files=files)


def seal(meta):
    return collect.exp.digest(json.dumps(meta, sort_keys=True))


def verify(folder, out):
    stored = json.loads((out / "manifest.json").read_text(encoding="utf-8"),
                        object_pairs_hook=collect.runner.unique_pairs)
    groups, meta = manifest(folder)
    if seal(stored) != seal(meta):
        raise ValueError("原始回答或补充约定变化")
    return groups, seal(meta)


def run(folder, out):
    _, meta = manifest(folder)
    out.mkdir(exist_ok=False)
    with (out / "manifest.json").open("x", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print("supplement", seal(meta), flush=True)
    for index, (model, _) in enumerate(collect.exp.BLOCKS):
        groups, digest = verify(folder, out)
        collect.runner.require_model(model)
        with (out / f"block-{index}.jsonl").open("x", encoding="utf-8") as f:
            def write(row):
                print(json.dumps(row, ensure_ascii=False), file=f, flush=True)

            count = 0

            def observe(fields, text):
                nonlocal count
                if collect.runner.bench.identity(model) != collect.exp.WEIGHTS[model]:
                    raise RuntimeError("权重变化")
                row = collect.runner.observe(model, text, "pages")
                write(dict(**fields, **row))
                count += 1
                return row

            write(dict(manifest=digest, block=index, model=model))
            for _ in walk(groups, index, observe):
                pass
            collect.runner.require_model(model)
            verify(folder, out)
            write(dict(complete=True))
            print("block", index, model, "calls", count, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.folder, args.out)
