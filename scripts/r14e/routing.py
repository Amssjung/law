"""按需复核只接收首次结果与同版原文。复核触发不代表允许采纳或对外使用。"""
import re

from scripts.r14c import review
from scripts.r14d import panel

SINGLE = "保留单路"
FAILED = "首次未完成"
DENIED = "禁止处理"
RISK = re.compile(r"授权|权限|委托|代签|代收|批准|免除|减免|支付|付款|收款|退款|退还|结清|偿还|赔偿|担保")


def decide(task, first, current):
    """current 读取当前任务和授权。入口不接收预标、其他角色的判断或题型。"""
    if (first.task != task or first.role != "support" or not task.run.strip() or not task.model.strip()
            or (first.directions is not None and not isinstance(first.directions, tuple))):
        return DENIED

    def authorize(frame):
        active, access = current()
        return access if active == task and frame == task.frame else None

    reading = review.Reading(task.frame, task.claim, first.directions)
    report = review.review(task.frame, (task.claim,), (reading,), authorize)
    if not report.items:
        return DENIED
    if first.directions is None:
        return FAILED
    item, = report.items
    if RISK.search(task.claim):
        return "授权或资金"
    if review.rules.CLAUSES.search(task.claim):
        return "并列事项"
    if item.status == "判断分歧":
        return "原文核验分歧"
    if all(v != "不足" for v in first.directions):
        return "正反冲突或同向多引"
    if any(e.checked is None and e.reported != "不足" for e in item.evidence):
        return "关键判断超出核验范围"
    return SINGLE


def roles(reason):
    if reason == DENIED:
        return ()
    if reason in (SINGLE, FAILED):
        return ("support",)
    return ("support", "check", "counter")


def task_for(p, model):
    case = f"r14e/{p.family}"
    frame = review.Frame(case, p.key, tuple(review.Page(case, p.key, t) for t in p.texts))
    return panel.Task(frame, p.claim, f"{p.key}/{p.swap}/{p.repeat}", model)


def simulated(task, directions):
    """只在冻结的虚构样本中使用授权模拟。"""
    first = panel.Receipt(task, "support", directions)
    return decide(task, first, lambda: (task, review.Access(True, True)))
