"""把真实的复核轨迹交给审核人。评分用的重读答案不能直接当作建议。"""
from dataclasses import dataclass

from scripts.r14f import advice, recheck


@dataclass(frozen=True)
class Evidence:
    page: str
    quote: str
    initial: str
    program: str | None
    reason: str
    response: str | None
    suggestion: str | None
    status: str
    counter_signal: bool


@dataclass(frozen=True)
class Review:
    task: recheck.panel.Task
    evidence: tuple[Evidence, Evidence]


def prepare(task, first, current, ask):
    """只走正式建议。复核失败整轮不展示，范围外和未解决项仅展示原文与分歧。"""
    result = advice.reconsider(task, first, current, ask)
    if result is None or result.proposal("advice") is None:
        return None
    response = dict(result.replies).get("advice")
    evidence = []
    for i, state in enumerate(result.states("advice")):
        initial = result.first[i]
        checked, reason = result.rules[i]
        reply = response[i] if response else None
        directions = (initial, checked, reply)
        if i in result.disputed:
            # 复核选了第三个方向也属于未解决，不能默默替换原判断。
            suggestion = checked if reply == checked else None
        elif reply is not None and reply != initial:
            suggestion = None
            state = "非争议段出现新异议，待核"
        else:
            suggestion = initial if checked == initial else None
        evidence.append(Evidence("AB"[i], task.frame.pages[i].text, initial, checked, reason, reply,
                                 suggestion, state, "反驳" in directions))
    if not recheck.permitted(task, current):
        return None
    return Review(task, tuple(evidence))
