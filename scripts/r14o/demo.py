"""运行 python -m scripts.r14o.demo 查看同一虚构订单在五版材料下的复核变化。"""
from scripts.r14g import handoff
from scripts.r14m import collect
from scripts.r14n import clarify
from scripts.r14o import history as h


def run(write=print):
    p = next(p for half in collect.trials() for p in half if p.family == 1 and p.kind == "amend" and not p.swap)
    task = collect.task_for(p, "固定回执")
    grant = clarify.Access(True, True, "演示审核人", True, 1)

    def ask(role, claim, prompt):
        return handoff.Receipt(task, role, ("不足", "不足"), claim)

    session = clarify.Session(task, lambda: (task, grant), ask)
    ticket = session.view().ticket
    docs = (
        h.Material(task.scope, "V3", "【订单BX-31】2026年5月20日，更正版本V2为映湖公司已寄出样本。"),
        h.Material(task.scope, "V4", "【订单BX-31】2026年5月22日，更正版本V3为甲方未寄出样本。"),
        h.Material(task.scope, "V5", "【订单BX-31】2026年5月24日，版本V3失效。"),
    )
    write("虚构案演示。固定中性回执，未登记事项发生日。下列日期仅为记载日期。")
    for i in range(len(docs) + 1):
        bundle = h.Bundle(task, i + 1, ticket, docs[:i])
        result = h.trace(session, bundle, lambda: bundle)
        if not result:
            raise RuntimeError("本轮材料或授权已发生变化")
        for n in result.nodes[-1:] if i else result.nodes:
            write(f"\n{n.key}　{n.quote}")
        for claim, item in zip(task.claim.split("且"), result.items, strict=True):
            write(f"  {claim}　引用路径 {' → '.join(item.path)}")
            if item.source:
                a = item.source
                write(f"    仍可回查 V1 原句“{result.nodes[0].quote[a.start:a.end]}”")
            if item.counters:
                write(f"    保留相反记载 {'、'.join(item.counters)}，交人工核实")
            if item.invalid:
                write(f"    停用 {'、'.join(item.invalid)}，不自动恢复旧版")
            if item.issues:
                write("    " + "，".join(f"{key} {reason}" for key, reason in item.issues))


if __name__ == "__main__":
    run()
