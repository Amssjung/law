"""回放已冻结的 R14-M 回答。按互斥的模拟回答分别核实，不推算真实人工节省。"""
import argparse
import json
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from scripts.r14 import read
from scripts.r14g import handoff
from scripts.r14m import collect, review, score as previous, timeline as tl
from scripts.r14n import clarify as c

FILES = ("scripts/r14m/score.py", "scripts/r14/read.py", "scripts/r14n/protocol.md",
         "scripts/r14n/clarify.py", "scripts/r14n/score.py")
SAME, DIFFERENT = "原事项主体", "另一方"


def manifest(folder):
    return dict(parent=collect.verify(folder),
                files={f: collect.exp.digest((collect.exp.ROOT / f).read_text(encoding="utf-8")) for f in FILES},
                blocks={f.name: sha256(f.read_bytes()).hexdigest() for f in sorted(folder.glob("*.jsonl"))})


def require(condition, message):
    if not condition:
        raise ValueError(message)


def replay(p, model, old, rows):
    task = collect.task_for(p, model)
    pending = iter(rows.values())

    def ask(role, claim, prompt):
        row = next(pending, None)
        read.validate(row, dict(key=p.key, swap=p.swap, role=role, method="pages",
                                prompt_sha256=collect.exp.digest(prompt)), False)
        return handoff.Receipt(task, role, collect.directions(row), claim)

    grant = c.Access(True, True, "模拟审核人", True, 1)
    session = c.Session(task, lambda: (task, grant), ask, reverse_parts=bool(p.swap))
    view = session.view()
    require(next(pending, None) is None and view and view.report == view.original == old,
            "原答未耗尽或重放的原判有变化")
    return session, view


def branches(p, model, old, rows, labels, total):
    session, view = replay(p, model, old, rows)
    require(bool(view.question) == (p.kind == "unclear"), "补问范围错误")
    if not view.question:
        require(session.respond(view.ticket, c.CONFIRM, "1") is None, "没有补问却采纳确认")
        total.update(unchanged=1, unchanged_extra=view.report.status != handoff.FULL)
        return {}, {}
    origin, *_ = previous.expected(p, labels)
    page, changed = 1 - origin, labels[p.claim][1]
    source = view.question
    require(source.page == page and source.quote == p.texts[page] and source.term == "经办人"
            and source.choices == tuple((a.key, a.name, a.role) for a in p.parties), "原句或选项错位")
    total.update(questions=1)
    # 预标只用来模拟不同的人工选择和检查结果，不传给提问与判读逻辑。
    options = ((SAME, c.CONFIRM, p.parties[changed].key),
               (DIFFERENT, c.CONFIRM, p.parties[1 - changed].key),
               (c.OTHER, c.OTHER, ""), (c.UNSURE, c.UNSURE, ""), (c.DECLINE, c.DECLINE, ""))
    details, checks = {}, {}
    for label, decision, party in options:
        if label != SAME:
            session, view = replay(p, model, old, rows)
        require(view.question == source, "相同输入的问题发生变化")
        answer = session.respond(view.ticket, decision, party)
        require(answer and not answer.question and answer.original is view.original
                and session.respond(view.ticket, decision, party) is None, "回答缺失或允许重复提交")
        report, history = answer.report, answer.history
        check = report.check
        require(report.status not in (handoff.LINK, handoff.FULL) and report.previous is view.original.previous
                and report.original_alerts == old.original_alerts and check.records[origin] is view.original.check.records[origin]
                and tuple(r.text for r in check.records) == p.texts
                and all(not prior or now for prior, now in zip(old.notices, report.notices, strict=True)),
                "原判、异议或未更正记录变化")
        require(len(history) == 1 and history[0].source == source and history[0].decision == decision
                and history[0].party == party and history[0].check == check, "答复历史不符")
        if label == SAME:
            targets = tuple((1 - changed,) if i == origin else () for i in (0, 1))
            require(check.relation == tl.LINKED and check.affected == (changed,) and check.usable == targets
                    and check.counters == tuple(i == page for i in (0, 1))
                    and report.notices[page] == review.MATCH and report.notices[origin] == old.notices[origin],
                    "同一主体的反证、受影响项或剩余出处错误")
            total.update(matched=1, located=1, prior_notice=bool(old.notices[page]),
                         new_notice=not old.notices[page], still_extra=report.status != handoff.FULL)
        else:
            require(check.relation == tl.UNBOUND and check.usable == ((), ()) and not any(check.counters)
                    and report.notices == old.notices, "未能对应主体却产生关联")
            total.update(held=1)
        if decision == c.CONFIRM:
            entry, = check.records[page].actions
            require((entry.name, entry.party, entry.start) == (source.term, party, source.start), "称谓越界")
            withdrawn = session.respond(answer.ticket, c.WITHDRAW)
            require(withdrawn and withdrawn.report is view.original and not withdrawn.question
                    and withdrawn.history[:-1] == history and withdrawn.history[-1].decision == c.WITHDRAW
                    and session.respond(answer.ticket, c.WITHDRAW) is None, "撤回未还原或旧答复重放")
            history = withdrawn.history
            total.update(confirmations=1, withdrawals=1)
        else:
            require(report is view.original, "未授权绑定却改变原判")
        details[label] = dict(status=report.status, events=[asdict(e) for e in history])
        checks[label] = check
    return details, checks


def summarize(group, model, labels):
    baseline = previous.summarize(group, labels)
    require(baseline["qualifies"], "原试验不满足回放条件")
    total, pairs, details = Counter(), {}, []
    for (key, swap), (p, old, rows) in group.items():
        outcomes, checks = branches(p, model, old, rows, labels, total)
        if checks:
            pairs[key, swap] = checks
            details.append(dict(key=key, family=p.family, swap=swap, original=asdict(old), branches=outcomes))
    for (key, swap), checks in pairs.items():
        if not swap:
            require(checks == {k: previous.reversed_check(v) for k, v in pairs[key, 1].items()}, "交换段落后核对有变")
            total.update(pairs=1)
    require(total["questions"] == total["matched"] == total["located"] == total["still_extra"] == 24
            and total["held"] == 96 and total["pairs"] == 12 and total["unchanged"] == 168
            and total["confirmations"] == total["withdrawals"] == 48, "补问或分支计数不符")
    counts = baseline["totals"]
    return dict(replayed=counts["calls"], extra_before=counts["extra"],
                extra_after=total["unchanged_extra"] + total["still_extra"],
                totals=total, details=details)


def report(folder, frozen):
    require(frozen == manifest(folder), "冻结文件已变化")
    groups, hashes = previous.inputs(folder)
    require(hashes == frozen["blocks"], "原答与冻结清单不一致")
    labels = previous.gold()
    models = {model: summarize(group, model, labels) for model, group in groups.items()}
    require(frozen == manifest(folder), "回放期间文件发生变化")
    return dict(manifest=frozen, models=models, expand=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("frozen", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.output is None:
        data = manifest(args.folder)
        target = args.frozen
    else:
        frozen = json.loads(args.frozen.read_text(encoding="utf-8"), object_pairs_hook=collect.runner.unique_pairs)
        data = report(args.folder, frozen)
        target = args.output
        for model, result in data["models"].items():
            print(model, json.dumps({k: v for k, v in result.items() if k != "details"}, ensure_ascii=False))
    with target.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    print("saved", target, sha256(target.read_bytes()).hexdigest())
