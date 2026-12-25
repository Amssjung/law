"""同案分项审核。原句、反证和不同意见不可被跨段关联覆盖。"""
from dataclasses import dataclass

from scripts.r14d import panel
from scripts.r14f import recheck
from scripts.r14g import facts

FULL = "同段支持两项，待审核"
LINK = "分散且同编号，待人工确认关联"
BLOCK = "编号不同，不合并"
MISSING = "缺少共同编号，关联待核"
PARTIAL = "依据不全，待补证"
COUNTER = "存在反证线索，优先核对原文"
DISAGREE = "分项判断不一致，待核"
UNKNOWN = "程序未覆盖，待核"


@dataclass(frozen=True)
class Receipt(panel.Receipt):
    claim: str


@dataclass(frozen=True)
class Evidence:
    page: str
    quote: str
    reference: str | None
    reported: str
    checked: str | None
    reason: str
    counter: bool


@dataclass(frozen=True)
class Item:
    claim: str
    evidence: tuple[Evidence, Evidence]


@dataclass(frozen=True)
class Report:
    task: panel.Task
    items: tuple[Item, Item]
    status: str


def status(items):
    cells = [e for item in items for e in item.evidence]
    if any(e.counter for e in cells):
        return COUNTER
    if any(e.checked is not None and e.checked != e.reported for e in cells):
        return DISAGREE
    if any(e.checked is None for e in cells):
        return UNKNOWN
    pages = [{e.page for e in item.evidence if e.checked == "支持"} for item in items]
    if not all(pages):
        return PARTIAL
    if pages[0] & pages[1]:
        return FULL
    a, b = items[0].evidence
    if not a.reference or not b.reference:
        return MISSING
    return LINK if a.reference == b.reference else BLOCK


def prepare(task, receipts, current):
    """只接收两个已交齐的原始子项回答。整句对照、错轮或越权回答均不能参与。"""
    if not recheck.permitted(task, current):
        return None
    parts = facts.split(task.claim)
    if not parts:
        return None
    pages = tuple(facts.check(parts, p.text) for p in task.frame.pages)
    expected = dict(zip(("left", "right"), (p.text for p in parts), strict=True))
    answers = {}
    for receipt in receipts:
        if (not isinstance(receipt, Receipt) or receipt.role not in expected or receipt.role in answers
                or receipt.claim != expected[receipt.role] or not recheck.valid(receipt, task, receipt.role)
                or receipt.directions is None):
            return None
        answers[receipt.role] = receipt.directions
    if answers.keys() != expected.keys():
        return None
    items = []
    for i, (role, claim) in enumerate(expected.items()):
        evidence = []
        for name, page, predicted in zip("AB", pages, answers[role], strict=True):
            checked = page.directions[i]
            evidence.append(Evidence(name, page.quote, page.reference, predicted, checked,
                                     page.reasons[i], "反驳" in (predicted, checked)))
        items.append(Item(claim, tuple(evidence)))
    report = Report(task, tuple(items), status(items))
    return report if recheck.permitted(task, current) else None
