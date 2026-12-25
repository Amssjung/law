"""离线分流与出处复核。原建议和原始回答始终保留，出处检查只能转回人工。"""
from dataclasses import dataclass

from scripts.r14f import recheck
from scripts.r14g import facts, handoff
from scripts.r14h import routing
from scripts.r14i import attribution, policy
from scripts.r14j import anchors
from scripts.r14k import source

HOLD = "支持事项与原文未逐项对应，待核"


@dataclass(frozen=True)
class Checked:
    original: routing.Result
    pages: tuple
    strict: str
    status: str


def eligible(plan, pages):
    # 两套解析都明确，且一段完全无关，另一段仅有一项与目标对应。
    if (plan.reason != routing.PART or len(pages) != 2 or len(plan.pages) != 2
            or any(not page or page.quote != old.quote or page.directions != old.directions
                   for old, page in zip(plan.pages, pages, strict=True))):
        return False
    return (sum(page.directions == source.UNRELATED for page in pages) == 1
            and sum(page.directions.count("支持") for page in pages) == 1
            and all("反驳" not in page.directions for page in pages))


def paired(task, plan, current, ask):
    """按 R14-I 整句提示同时读两段。只在分歧位置且独立重读一致时改动待审判断。"""
    texts = tuple(p.text for p in task.frame.pages)
    replies = []
    for role in ("single", "review"):
        text = policy.question(role, task.claim, texts)
        if not recheck.permitted(task, current):
            return None
        reply = ask(role, task.claim, text)
        if (not recheck.permitted(task, current) or not isinstance(reply, handoff.Receipt)
                or not recheck.valid(reply, task, role) or reply.claim != task.claim or reply.directions is None):
            return None
        replies.append(reply)
        if reply.directions == plan.checked:
            break
    first = replies[0].directions
    changed = tuple(i for i in (0, 1) if first[i] != plan.checked[i]
                    and replies[-1].directions[i] == plan.checked[i])
    guess = tuple(plan.checked[i] if i in changed else first[i] for i in (0, 1))
    alerts = tuple(any(r.directions[i] == "反驳" for r in replies) for i in (0, 1))
    # 此路径没有完整的支持来源，即便两次都答支持也不能形成建议。
    status = handoff.COUNTER if any(alerts) else handoff.DISAGREE if len(replies) > 1 else handoff.PARTIAL
    return routing.Result(task, plan, tuple(replies), guess, alerts, status,
                          routing.trigger(first, plan.checked), changed)


def verify(result, current):
    if not result or not recheck.permitted(result.task, current):
        return None
    task = result.task
    parts = attribution.split(task.claim)
    pages = tuple(source.locate(p.text, parts) for p in task.frame.pages)
    strict = status = result.status
    if status in (handoff.FULL, handoff.LINK):
        if (not parts or result.plan.parts != parts or len(result.plan.pages) != 2
                or not result.prediction or len(result.prediction) != 2 or any(result.alerts)):
            return None
        expected = (("left", parts[0].text), ("right", parts[1].text)) if result.items else (("single", task.claim),)
        if len(result.replies) != len(expected):
            return None
        for (role, claim), reply in zip(expected, result.replies, strict=True):
            if (not isinstance(reply, handoff.Receipt) or not recheck.valid(reply, task, role)
                    or reply.claim != claim or reply.directions is None):
                return None
        if not result.items and (result.replies[0].directions != result.prediction
                                 or result.prediction != result.plan.checked):
            return None
        if result.items and (tuple(x.claim for x in result.items) != tuple(p.text for p in parts)
                             or any(len(x.evidence) != 2 for x in result.items)):
            return None
        found = set()
        together = False
        for i, original in enumerate(task.frame.pages):
            if original.text != result.plan.pages[i].quote:
                return None
            if result.items:
                cells = tuple(x.evidence[i] for x in result.items)
                if any(c.quote != original.text or c.page != "AB"[i] or c.checked != c.reported
                       or c.reported != result.replies[j].directions[i] or c.counter
                       or c.reported not in ("支持", "不足") for j, c in enumerate(cells)):
                    return None
                indices = tuple(j for j, c in enumerate(cells) if c.reported == "支持")
            else:
                indices = (0, 1) if result.prediction[i] == "支持" else ()
            if not indices:
                continue
            found.update(indices)
            together |= len(indices) == 2
            if not anchors.anchored(original.text, tuple(parts[j] for j in indices)):
                strict = HOLD
            if not pages[i] or not pages[i].supports(indices):
                status = HOLD
        if found != {0, 1} or together != (result.status == handoff.FULL):
            return None
        if result.status == handoff.LINK:
            refs = [facts.REF.match(p.text) for p in task.frame.pages]
            if not all(refs) or refs[0][0] != refs[1][0]:
                return None
        if any(p and "反驳" in p.directions for p in pages):
            status = HOLD
    return Checked(result, pages, strict, status) if recheck.permitted(task, current) else None


def execute(task, current, ask, *, reverse_parts=False):
    if not recheck.permitted(task, current):
        return None
    texts = tuple(p.text for p in task.frame.pages)
    plan = attribution.choose(task.claim, texts)
    pages = tuple(source.locate(t, plan.parts) for t in texts)
    if eligible(plan, pages):
        result = paired(task, plan, current, ask)
    else:
        result = policy.execute(task, current, ask, reverse_parts=reverse_parts)
    return verify(result, current)
