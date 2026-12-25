"""同题对照 R14-I 与逐段状态提取。按需选路在任何模型调用之前完成。"""
import argparse
import json
from collections import Counter
from pathlib import Path
from time import perf_counter

from scripts.r14 import collect as runner, experiment as exp
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14g import handoff
from scripts.r14g.collect import Trial
from scripts.r14i import attribution, collect as previous, policy
from scripts.r14j import applicability as app

DATA = Path(__file__).with_name("examples.txt")
EXPECTED = "0ef96f138502e858650322111370209c7e72ea04e5759c16ff89f643e167f647"
SOURCES = (*previous.SOURCES, "scripts/r14j/examples.txt", "scripts/r14j/protocol.md",
           "scripts/r14j/applicability.py", "scripts/r14j/collect.py")
MODES = ("previous", "separate", "adaptive")


def trials():
    raw = DATA.read_text(encoding="utf-8").rstrip()
    if exp.digest(raw) != EXPECTED:
        raise ValueError("题集摘要变化")
    used = {s for suite in (previous, previous.previous) for half in suite.trials() for p in half
            for s in (p.claim, *p.texts)}
    halves, counts = [[], []], Counter()
    for family, line in enumerate(raw.splitlines()[1:], 1):
        group, claim, a, b, full, no, denied, actor, obj, gap, hard, marks, other, targets = line.split("|")
        fields = claim, full, no, actor, obj, gap, hard, other
        parts = attribution.split(claim)
        if (not all(fields) or len(set(fields)) != len(fields) or used.intersection(fields)
                or denied not in ("1", "2") or len(marks) != 3 or set(marks) - set("支反缺")
                or len(targets) != 3 or set(targets) - set("12")
                or not parts or tuple(t.text for t in parts) != (a, b)):
            raise ValueError(f"第 {family} 组缺项、重复或拆分有误")
        used.update(fields)
        stratum = (group, parts[0].actor == parts[1].actor)
        half = counts[stratum]
        counts[stratum] += 1
        pairs = (("full", full, other), ("counter", no, other), ("conflict", full, no),
                 ("actor", actor, other), ("object", obj, other), ("gap", gap, other), ("hard", hard, other))
        for i, (kind, x, y) in enumerate(pairs):
            key = exp.digest("|".join((claim, x, y)))[:16]
            for swap in (0, 1):
                texts = (x, y) if (i + family + swap) % 2 else (y, x)
                halves[half].append(Trial(family, group, claim, texts, key, swap, kind))
    if (len(counts) != 6 or set(counts.values()) != {2}
            or len({p.identity for h in halves for p in h}) != 168):
        raise ValueError("分层不完整")
    return [sorted(h, key=lambda p: exp.digest(str(p.identity))) for h in halves]


def task_for(p, model):
    case = f"r14j/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, text) for text in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}", model)


def exercise(p, model, observe):
    task = task_for(p, model)
    rows, calls, results = {}, {"previous": [], "separate": []}, {}
    keys = app.keys_for(attribution.split(task.claim))
    pages = tuple(app.check(keys, page.text) for page in task.frame.pages)
    selected = "separate" if app.needs_reading(pages) else "previous"

    def current():
        return task, review.Access(True, True)

    def get(mode, role, text):
        if role in rows or len(calls[mode]) >= 2:
            raise ValueError("重复请求或预算超限")
        method = "states" if mode == "separate" else "pages"
        fields = dict(key=p.key, swap=p.swap, role=role, method=method, prompt_sha256=exp.digest(text))
        calls[mode].append(role)
        row = rows[role] = observe(fields, text)
        return previous.directions(row)

    def ask_old(role, claim, text):
        return handoff.Receipt(task, role, get("previous", role, text), claim)

    def ask_new(position, query, text):
        pair = get("separate", "page_" + "AB"[position], text)
        return app.Reading(task, position, query, pair) if pair is not None else None

    for mode in (("separate", "previous") if (p.family + p.swap) % 2 else ("previous", "separate")):
        if mode == "previous":
            result = policy.execute(task, current, ask_old, "selective", reverse_parts=bool(p.swap))
        else:
            result = app.execute(task, current, ask_new, reverse=bool(p.swap))
        if result is None and not any("error" in rows[r] for r in calls[mode]):
            raise ValueError("任务检查失败")
        results[mode] = result
    results["adaptive"], calls["adaptive"] = results[selected], calls[selected]
    return selected, results, calls, rows


def observe(model, text, method):
    if method == "pages":
        return runner.observe(model, text, "pages")
    if method != "states":
        raise ValueError("未知输出格式")
    start = perf_counter()
    try:
        reply = exp.local.api("generate", dict(model=model, prompt=text, options=exp.local.OPTIONS,
                                               format=app.SCHEMA, think=False, stream=False))
        if (not isinstance(reply, dict) or reply.get("model") != model
                or reply.get("remote_host") or reply.get("remote_model")):
            raise RuntimeError("响应身份不符")
        if (reply.get("done") is not True or reply.get("done_reason") != "stop"
                or reply.get("error") or reply.get("tool_calls") or not isinstance(reply.get("response"), str)):
            raise ValueError
        answer = json.loads(reply["response"], object_pairs_hook=runner.unique_pairs)
        if (not isinstance(answer, dict) or set(answer) != {"A", "B"}
                or any(v not in app.STATES for v in answer.values())
                or any(type(reply.get(k)) is not int or reply[k] < 0
                       for k in ("prompt_eval_count", "eval_count", "load_duration"))):
            raise ValueError
        result = dict(answer=answer, tokens=reply["prompt_eval_count"], output=reply["eval_count"],
                      load_ms=round(reply["load_duration"] / 1e6, 3))
    except (ValueError, RecursionError, TypeError):
        result = dict(error="invalid")
    except OSError:
        result = dict(error="connection")
    return dict(**result, ms=round(1000 * (perf_counter() - start), 3))


def manifest():
    return dict(files={f: exp.digest((exp.ROOT / f).read_text(encoding="utf-8")) for f in SOURCES},
                blocks=list(map(list, exp.BLOCKS)), weights=exp.WEIGHTS, options=exp.local.OPTIONS,
                pages=runner.SCHEMAS["pages"], states=app.SCHEMA, think=False, trials=336, cap=2)


def verify(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf-8"), object_pairs_hook=runner.unique_pairs)
    if json.dumps(meta, sort_keys=True) != json.dumps(manifest(), sort_keys=True):
        raise ValueError("冻结清单不符")
    return exp.digest(json.dumps(meta, sort_keys=True))


def freeze(folder):
    for model in exp.WEIGHTS:
        runner.require_model(model)
    for half in trials():
        for p in half:
            def fake(fields, text):
                value = app.ABSENT if fields["method"] == "states" else "不足"
                return dict(**fields, answer={"A": value, "B": value})
            exercise(p, exp.SMALL, fake)
    folder.mkdir(exist_ok=False)
    with (folder / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest(), out, ensure_ascii=False, indent=2)
    print("frozen", verify(folder), "336 trials")


def run(folder, index):
    seal = verify(folder)
    model, half = exp.BLOCKS[index]
    runner.require_model(model)
    with (folder / f"block-{index}.jsonl").open("x", encoding="utf-8") as out:
        def write(row):
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

        def request(fields, text):
            if runner.bench.identity(model) != exp.WEIGHTS[model]:
                raise RuntimeError("本机权重变化")
            row = dict(**fields, **observe(model, text, fields["method"]))
            write(row)
            return row

        write(dict(manifest=seal, block=index, model=model))
        count = 0
        for i, p in enumerate(trials()[half], 1):
            _, _, _, rows = exercise(p, model, request)
            count += len(rows)
            if i % 12 == 0:
                print("block", index, model, i, "/ 84 trials", count, "requests", flush=True)
        runner.require_model(model)
        verify(folder)
        write(dict(complete=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("freeze", "all", "0", "1", "2", "3"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze(args.folder)
    else:
        for index in range(len(exp.BLOCKS)) if args.action == "all" else (int(args.action),):
            run(args.folder, index)
