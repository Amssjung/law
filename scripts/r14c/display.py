"""采集后的离线展示。分开标明谁提示了反证，不修改冻结分数。"""
from scripts.r14c.review import review


def counter_label(evidence):
    if evidence.checked == "反驳":
        return "双方均提示反证" if evidence.reported == "反驳" else "仅程序提示反证"
    if evidence.reported == "反驳":
        return "模型提示反证，程序未覆盖" if evidence.checked is None else "模型提示反证，程序有分歧"
    return ""


def render(frame, claims, readings, authorize):
    """只接受待核对的整批输入，经本次鉴权后产生纯文本。"""
    report = review(frame, claims, readings, authorize)
    if not report.items:
        return report.status
    lines = [report.status, "仅供人工复核。反证线索须逐条核对原文。"]
    for index, item in enumerate(report.items, 1):
        lines.append(f"\n{index}. {item.claim}　【{item.status}】")
        for e in item.evidence:
            alert = counter_label(e)
            note = f"　【{alert}】" if alert else ""
            lines.append(f"  {e.page}　{e.quote}{note}")
            lines.append(f"     模型判为{e.reported}，程序核对为{e.checked or '未覆盖'}（{e.reason}）")
    return "\n".join(lines)
