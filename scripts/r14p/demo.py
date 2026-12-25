"""显示单组虚构材料与独立核对结果，无需模型或数据库。"""
import argparse

from scripts.r14p import collect, leads


def show(trial, write=print):
    session, bundle = collect.opening(trial)
    value = leads.inspect(session, bundle, lambda: bundle)
    if not value:
        raise RuntimeError("任务、材料或授权变化")
    trace, hints = value
    write(f"{trial.key}　{trace.scope.goal}")
    for key, quote in dict.fromkeys((n.key, n.quote) for n in trace.nodes):
        write(f"{key}　{quote}")
    for ref in trace.references:
        choices = "、".join(ref.candidates) or "无唯一对应"
        write(f"{ref.key} 第 {ref.slot + 1} 项指代“{ref.phrase}”　候选前版 {choices}")
    for i, item in enumerate(trace.items, 1):
        write(f"第 {i} 项　{' → '.join(item.path)}　末版定位 {item.tip or '待核'}")
        if item.counters:
            write("  相反记载　" + "、".join(item.counters))
        if item.invalid:
            write("  暂停使用　" + "、".join(item.invalid))
        for key, reason in item.issues:
            write(f"  {key}　{reason}")
    for lead in hints:
        write(f"补充线索，未接续版本　{lead.key} 第 {lead.slot + 1} 项　{lead.quote[lead.start:lead.end]}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    examples = collect.trials()
    parser.add_argument("key", choices=examples, nargs="?", default="A3")
    show(examples[parser.parse_args().key])
