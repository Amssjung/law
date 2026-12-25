"""沿用 R14-I 的交接和读法。仅附加分句出处、待核项及反证，不改变原答。"""
from dataclasses import dataclass

from scripts.r14f import recheck
from scripts.r14g import handoff
from scripts.r14i import policy
from scripts.r14k import verification
from scripts.r14l import context

HOLD = "局部依据受限或存在更正，待核"
PROPOSALS = (handoff.FULL, handoff.LINK)


@dataclass(frozen=True)
class Report:
    baseline: verification.Checked
    pages: tuple
    requested: tuple
    alerts: tuple
    status: str


def requested(result, position):
    if result.items:
        return tuple(j for j, item in enumerate(result.items)
                     if item.evidence[position].reported == "支持")
    return (0, 1) if result.prediction[position] == "支持" else ()


def execute(task, current, ask, *, reverse_parts=False):
    # 不接收调用者拼装的判读结果，只处理本次任务中权限与版本已核对的完整回执。
    result = policy.execute(task, current, ask, reverse_parts=reverse_parts)
    checked = verification.verify(result, current)
    if not checked:
        return None
    if not result.plan.parts:
        report = Report(checked, (), (), (), checked.status)
    else:
        pages = tuple(context.locate(p.text, result.plan.parts) for p in task.frame.pages)
        indices = tuple(requested(result, i) for i in range(2))
        alerts = tuple(old or page.counter for old, page in zip(result.alerts, pages, strict=True))
        status = checked.status
        if status in PROPOSALS:
            if any(alerts):
                status = handoff.COUNTER
            elif any(page.problem or any(f.direction == context.CONFLICT for f in page.findings)
                     or (req and not page.supports(req)) for page, req in zip(pages, indices, strict=True)):
                status = HOLD
        report = Report(checked, pages, indices, alerts, status)
    return report if recheck.permitted(task, current) else None
