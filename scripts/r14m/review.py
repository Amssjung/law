"""保持旧读法，分别呈现原始异议、事项对应的反证和需核对的范围问题。"""
from dataclasses import dataclass

from scripts.r14f import recheck
from scripts.r14g import facts, handoff
from scripts.r14i import attribution, policy
from scripts.r14l import review as previous
from scripts.r14m import timeline as tl

MATCH = "本事项有相反记载"
DISPUTE = "原有异议，需核实"
OUTSIDE = "另号异议，核对编号"
VOID = "撤回异议，核对效力"
GAP = "缺证异议，核对原文"
HOLD = "时序、主体或出处待核"


@dataclass(frozen=True)
class Report:
    previous: previous.Report | None
    supplemental: tuple
    check: tl.Check
    original_alerts: tuple[bool, bool]
    notices: tuple[str, str]
    status: str


def category(check, ref, i, prior):
    record = check.records[i]
    if check.counters[i]:
        return MATCH
    if not prior:
        return ""
    if check.relation == tl.SEPARATE and record.reference != ref:
        return OUTSIDE
    if check.relation == tl.RETRACTED and record.kind == tl.VOID:
        return VOID
    if record.kind == tl.GAP and record.reference == ref and check.relation == tl.CLEAR:
        return GAP
    return DISPUTE


def supplemental(task, current, ask, reverse, parts):
    """旧命题拆分拒绝已核对的专名时，使用同一分项提示。此路径永远交人工。"""
    replies = {}
    for i in ((1, 0) if reverse else (0, 1)):
        role, claim = ("left", "right")[i], parts[i].text
        text = policy.question(role, claim, tuple(p.text for p in task.frame.pages))
        if not recheck.permitted(task, current):
            return None
        reply = ask(role, claim, text)
        if (not recheck.permitted(task, current) or not isinstance(reply, handoff.Receipt)
                or not recheck.valid(reply, task, role) or reply.claim != claim or reply.directions is None):
            return None
        replies[i] = reply
    return replies[0], replies[1]


def execute(task, current, ask, *, reverse_parts=False):
    if not recheck.permitted(task, current):
        return None
    check = tl.assess(task)
    if not check:
        return None
    targets = tl.targets(task, tl.registry(task))
    parts = attribution.split(task.claim)
    if parts:
        if parts != tuple(facts.Fact(p.name, p.verb, p.obj, p.done) for p in targets):
            return None
        prior = previous.execute(task, current, ask, reverse_parts=reverse_parts)
        if not prior:
            return None
        replies, alerts, status = (), prior.alerts, prior.status
        if status in previous.PROPOSALS and (
                check.relation != tl.CLEAR or any(check.counters)
                or any(not set(indices) <= set(check.usable[i]) for i, indices in enumerate(prior.requested))):
            status = HOLD
    else:
        prior, status = None, HOLD
        replies = supplemental(task, current, ask, reverse_parts, targets)
        if not replies:
            return None
        alerts = tuple(any(r.directions[i] == "反驳" for r in replies) for i in (0, 1))
    notices = tuple(category(check, task.scope.reference, i, value) for i, value in enumerate(alerts))
    result = Report(prior, replies, check, alerts, notices, status)
    return result if recheck.permitted(task, current) else None
