"""重放已冻结的两段判读，追加有明确前版引用的虚构材料，核对各项历史。"""
import argparse
import json
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path

from scripts.r14m import collect, score as baseline
from scripts.r14n import clarify, score as prior
from scripts.r14n.score import require
from scripts.r14o import history as h

FILES = ("scripts/r14n/score.py", "scripts/r14o/protocol.md", "scripts/r14o/history.py", "scripts/r14o/score.py")
DAY = "2026-05-08"


def manifest(folder):
    return dict(parent=prior.manifest(folder),
                files={f: collect.exp.digest((collect.exp.ROOT / f).read_text(encoding="utf-8")) for f in FILES})


def inverse(text):
    require(text.count("已") + text.count("未") == 1, "虚构分项必须有一个明确的肯否标记")
    return text.translate(str.maketrans("已未", "未已"))


def scenarios(task, slot):
    first, second = task.claim.split("且")
    focus, other = (first, second) if slot == 0 else (second, first)

    def doc(key, day, body, event=DAY, ref=None):
        text = f"{ref or task.scope.reference}2026年5月{day}日，{body}。"
        return h.Material(task.scope, key, text, event)

    third = doc("V3", 20, "更正版本V2为" + focus)
    fourth = "更正版本V3为" + inverse(focus)
    chain = (third, doc("V4", 22, fourth))
    foreign = "【订单ZZ-99】"
    return {
        "连续更正": chain,
        "独立更正": (third, doc("V4", 22, "更正版本V1为" + inverse(other))),
        "分叉": (third, doc("V4", 22, "更正版本V2为" + inverse(focus))),
        "缺页": (doc("V3", 20, "更正版本V8为" + focus), chain[1]),
        "倒置": (third, doc("V4", 19, fourth)),
        "同日": (third, doc("V4", 20, fourth)),
        "发生日变化": (third, doc("V4", 22, fourth, "2026-05-09")),
        "中间版失效": (*chain, doc("V5", 24, "版本V3失效", "")),
        "末版撤回": (*chain, doc("V5", 24, "撤回版本V4", "")),
        "原版失效": (*chain, doc("V5", 24, "版本V1失效", "")),
        "另号干扰": (third, doc("V4", 22, fourth, ref=foreign)),
        "引用另号": (doc("V3", 20, "更正版本V2为" + focus, ref=foreign), chain[1]),
    }


# 由试验约定独立列出每个场景的路径终点、阻断位置和失效范围。
EXPECTED = {
    "连续更正": (4, (), ()),
    "独立更正": (3, (), ()),
    "分叉": (2, (("V2", h.FORK),), ()),
    "缺页": (2, (("V3", h.MISSING),), ()),
    "倒置": (4, (("V4", h.ORDER),), ()),
    "同日": (4, (("V4", h.ORDER),), ()),
    "发生日变化": (4, (("V4", h.EVENT),), ()),
    "中间版失效": (4, (("V5", h.INVALID),), ("V3", "V4")),
    "末版撤回": (4, (("V5", h.INVALID),), ("V4",)),
    "原版失效": (4, (("V5", h.INVALID),), ("V1", "V2", "V3", "V4")),
    "另号干扰": (3, (), ()),
    "引用另号": (2, (("V4", h.CROSS),), ()),
}


def verify(name, trace, slot, view, docs):
    end, issues, invalid = EXPECTED[name]
    path = tuple(f"V{i}" for i in range(1, end + 1))
    counters = ("V2",) if name in ("独立更正", "另号干扰") else ("V2", "V4")
    focus, other = trace.items[slot], trace.items[1 - slot]
    require(focus == h.Item(path, "" if issues else path[-1], issues, invalid, counters, None),
            f"{name} 更正、异议或失效范围不符")
    original = view.report.check
    i = next(j for j, r in enumerate(original.records) if r.kind == "记录")
    if name == "独立更正":
        expected = h.Item(("V1", "V4"), "V4", (), (), ("V4",), None)
    elif name == "原版失效":
        expected = h.Item(("V1",), "", issues, ("V1",), (), None)
    else:
        expected = h.Item(("V1",), "V1", (), (), (), original.records[i].actions[1 - slot])
    require(other == expected, f"{name} 另一项范围不符")
    require(trace.answers == view.history and trace.prior_status == view.report.status
            and trace.original_status == view.original.status, "确认历史或原判丢失")
    for node, index in zip(trace.nodes[:2], (i, 1 - i), strict=True):
        require(node.original_alert == view.original.original_alerts[index]
                and node.original_notice == view.original.notices[index] and node.notice == view.report.notices[index]
                and node.quote == original.records[index].text and node.actions == original.records[index].actions,
                "前两版原文或异议丢失")
    require([(n.key, n.quote, n.occurred) for n in trace.nodes[2:]] ==
            [(d.key, d.quote, d.occurred) for d in docs], "追加版本错位")
    for node in trace.nodes:
        for a in node.actions:
            phrase = node.quote[a.start:a.end]
            require(phrase.startswith(a.name) and a.verb in phrase and phrase.endswith(a.obj), "原文位置不符")


def exercise(p, model, old, rows, labels):
    session, view = prior.replay(p, model, old, rows)
    task = collect.task_for(p, model)
    slot = labels[p.claim][1]
    require(bool(view.question) == (p.kind == "unclear"), "起点补问错位")
    if view.question:
        view = session.respond(view.ticket, clarify.CONFIRM, p.parties[slot].key)
    require(view and view.report.check.affected == (slot,), "首个更正项不符")
    examples = scenarios(task, slot)
    require(examples.keys() == EXPECTED.keys(), "场景不完整")
    traces = {}
    for edition, (name, docs) in enumerate(examples.items(), 1):
        bundle = h.Bundle(task, edition, view.ticket, docs, DAY, DAY)
        result = h.trace(session, bundle, lambda: bundle)
        require(result is not None, f"{name} 缺少追溯结果")
        verify(name, result, slot, view, docs)
        reverse = replace(bundle, materials=docs[::-1])
        require(h.trace(session, reverse, lambda: reverse) == result, "追加材料顺序改变结果")
        traces[name] = result
    require(session.view() is view, "追溯改动了原审核")
    return traces


def summarize(group, model, labels):
    require(baseline.summarize(group, labels)["qualifies"], "两段回放基准失效")
    total, details, pairs = Counter(), [], {}
    for (key, swap), (p, old, rows) in group.items():
        total.update(raw=len(rows))
        if p.kind not in ("amend", "unclear"):
            continue
        traces = exercise(p, model, old, rows, labels)
        total.update(starts=1, used=len(rows), questions=p.kind == "unclear", scenarios=len(traces))
        pairs[key, swap] = {name: t.items for name, t in traces.items()}
        for t in traces.values():
            total.update(disputed=any(i.counters or i.issues for i in t.items),
                         held=any(i.issues for i in t.items),
                         sources=sum(i.source is not None for i in t.items),
                         invalid=sum(bool(i.invalid) for i in t.items))
        details.append(dict(key=key, swap=swap, family=p.family, kind=p.kind, slot=labels[p.claim][1],
                            scenarios={k: asdict(v) for k, v in traces.items()}))
    for (key, swap), checks in pairs.items():
        if not swap:
            require(checks == pairs[key, 1], "原记录与更正段换序后分项不一致")
            total.update(pairs=1)
    require(total["starts"] == 48 and total["pairs"] == total["questions"] == 24
            and total["scenarios"] == total["disputed"] == 576, "起点或争议计数不符")
    return dict(totals=total, details=details)


def report(folder, frozen):
    require(manifest(folder) == frozen, "清单已变化")
    groups, hashes = baseline.inputs(folder)
    require(frozen["parent"]["blocks"] == hashes, "回执发生变化")
    labels = baseline.gold()
    models = {model: summarize(group, model, labels) for model, group in groups.items()}
    require(manifest(folder) == frozen, "回放期间文件发生变化")
    return dict(manifest=frozen, models=models, expand=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.output is None:
        result = manifest(args.folder)
    else:
        result = report(args.folder, json.loads(args.frozen.read_bytes(), object_pairs_hook=collect.runner.unique_pairs))
        for model, group in result["models"].items():
            print(model, dict(group["totals"]))
    target = args.output or args.frozen
    with target.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
    print("saved", target)
