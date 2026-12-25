"""同一任务最多两次。只按命题和原文选首轮，复核不接收任何一方的答案。"""
from dataclasses import dataclass

from scripts.r14d import panel
from scripts.r14f import recheck
from scripts.r14g import facts, handoff, onepass

SINGLE, SPLIT, ADAPTIVE = "single", "split", "adaptive"
HOLD = "命题不能安全拆分，交人工"
UNCOVERED = "材料未完整覆盖，分项核对"
PART = "有单段只支持一项，分项核对"
CLEAR = "原文没有单项缺口，先核对整句"


@dataclass(frozen=True)
class Plan:
    reason: str
    parts: tuple
    pages: tuple

    @property
    def checked(self):
        return tuple(facts.whole(p.directions) for p in self.pages)


def choose(claim, texts):
    parts = facts.split(claim)
    if not parts:
        return Plan(HOLD, (), ())
    pages = tuple(facts.check(parts, text) for text in texts)
    if any(None in page.directions for page in pages):
        reason = UNCOVERED
    elif any(set(page.directions) == {"支持", "不足"} for page in pages):
        reason = PART
    else:
        reason = CLEAR
    return Plan(reason, parts, pages)


@dataclass(frozen=True)
class Result:
    task: panel.Task
    plan: Plan
    replies: tuple[handoff.Receipt, ...]
    prediction: tuple | None
    alerts: tuple
    status: str
    review_reason: str = ""
    changed: tuple = ()
    items: tuple = ()


def trigger(first, checked):
    reasons = []
    if any(a != b and b is not None for a, b in zip(first, checked, strict=True)):
        reasons.append("首判与程序不符")
    if any(set(pair) == {"支持", "反驳"} for pair in (first, checked)):
        reasons.append("两段存在正反冲突")
    return "、".join(reasons)


def prompt(role, claim, texts):
    question = panel.prompt("counter" if role == "review" else "support", claim, texts)
    text = onepass.NOTE + question if role in ("single", "review") else question
    if len(text.encode()) > recheck.semantics.LIMIT:
        raise ValueError("不截断原文或提示")
    return text


def execute(task, current, ask, mode=ADAPTIVE, *, reverse_parts=False):
    """ask 返回绑定任务、角色和子项的回执。失败或授权变化时不暴露部分答案。"""
    if mode not in (SINGLE, SPLIT, ADAPTIVE):
        raise ValueError("未知方案")
    if not recheck.permitted(task, current):
        return None
    texts = tuple(p.text for p in task.frame.pages)
    plan = choose(task.claim, texts)
    if not plan.parts:
        return Result(task, plan, (), None, (), HOLD) if recheck.permitted(task, current) else None
    replies = []

    def request(role, claim):
        question = prompt(role, claim, texts)
        if not recheck.permitted(task, current):
            return False
        receipt = ask(role, claim, question)
        if (not recheck.permitted(task, current) or not isinstance(receipt, handoff.Receipt)
                or not recheck.valid(receipt, task, role) or receipt.claim != claim or receipt.directions is None):
            return False
        replies.append(receipt)
        return True

    if mode == SPLIT or (mode == ADAPTIVE and plan.reason != CLEAR):
        jobs = tuple(zip(("left", "right"), plan.parts, strict=True))
        for role, part in jobs[::-1] if reverse_parts else jobs:
            if not request(role, part.text):
                return None
        review = handoff.prepare(task, replies, current)
        if review is None:
            return None
        prediction = tuple(facts.whole(pair) for pair in zip(*(r.directions for r in replies), strict=True))
        alerts = tuple(any(item.evidence[i].counter for item in review.items) for i in (0, 1))
        result = Result(task, plan, tuple(replies), prediction, alerts, review.status, items=review.items)
    else:
        if not request(SINGLE, task.claim):
            return None
        first = replies[0].directions
        checked = plan.checked
        reason = trigger(first, checked) if mode == ADAPTIVE else ""
        changed = ()
        if reason:
            if not request("review", task.claim):
                return None
            second = replies[1].directions
            changed = tuple(i for i in (0, 1) if first[i] != checked[i] and second[i] == checked[i])
        prediction = tuple(checked[i] if i in changed else first[i] for i in (0, 1))
        alerts = tuple(checked[i] == "反驳" or any(r.directions[i] == "反驳" for r in replies) for i in (0, 1))
        # 即使重读后相符，原有异议仍须人工核对。
        if any(alerts):
            status = handoff.COUNTER
        elif any(None in p.directions for p in plan.pages):
            status = handoff.UNKNOWN
        elif any(r.directions != checked for r in replies):
            status = "整句判断有分歧，待核"
        elif "支持" in prediction:
            status = handoff.FULL
        else:
            status = handoff.PARTIAL
        result = Result(task, plan, tuple(replies), prediction, alerts, status, reason, changed)
    return result if recheck.permitted(task, current) else None
