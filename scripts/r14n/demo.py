"""固定虚构材料、固定中性回执。运行 python -m scripts.r14n.demo 体验补问和撤回。"""
from scripts.r14g import handoff
from scripts.r14m import collect, timeline as tl
from scripts.r14n import clarify as c


def example():
    p = next(p for half in collect.trials() for p in half if p.family == 1 and p.kind == "unclear" and not p.swap)
    task = collect.task_for(p, "固定回执")
    grant = c.Access(True, True, "演示审核人", True, 1)

    def ask(role, claim, prompt):
        return handoff.Receipt(task, role, ("不足", "不足"), claim)

    return task, c.Session(task, lambda: (task, grant), ask)


def show(view, parts, write):
    report = view.report
    check = report.check
    write(f"当前核对　{check.relation}。{report.status}。")
    if view.history:
        last = view.history[-1]
        label = next((name for key, name, _ in last.source.choices if key == last.party), "")
        write(f"第 {last.revision} 次操作　{last.reviewer}　{last.decision} {label}")
    for page, record in enumerate(check.records):
        if report.notices[page]:
            write(f"{report.notices[page]}　{record.text}")
        for i in check.usable[page]:
            action = next(a for a in record.actions if a.key == parts[i].key)
            write(f"仍可回查的原句　{record.text[action.start:action.end]}")
    if check.relation == tl.LINKED:
        write("受影响项的两条记载都要核实，未改写原文。")


def run(read=input, write=print):
    task, session = example()
    parts = tl.targets(task, tl.registry(task))
    write("虚构案演示。使用固定中性回执，不调用模型，不写入案件。")
    write(f"核对目标　{task.claim}")
    for page, record in zip("AB", task.frame.pages, strict=True):
        write(f"{page} 段　{record.text}")
    while view := session.view():
        show(view, parts, write)
        if view.question:
            write(view.question.prompt())
            choices = [(f"{name}（{role}）", c.CONFIRM, key) for key, name, role in view.question.choices]
            choices.extend((s, s, "") for s in (c.OTHER, c.UNSURE, c.DECLINE))
        elif view.history and view.history[-1].decision == c.CONFIRM:
            choices = [(c.WITHDRAW, c.WITHDRAW, "")]
        else:
            choices = [(c.REOPEN, c.REOPEN, "")]
        options = {str(i): item for i, item in enumerate(choices, 1)}
        write("　".join(f"{index} {choice[0]}" for index, choice in options.items()) + "　0 退出")
        try:
            answer = read("请选择编号　").strip()
        except EOFError:
            break
        if answer == "0":
            break
        if answer not in options:
            write("未选择有效编号，未作变更。")
            continue
        if not session.respond(view.ticket, *options[answer][1:]):
            write("本次回答未生效，请重新核对权限和材料版本。")
            break


if __name__ == "__main__":
    run()
