"""分级核对的离线原型。只有审核视图，没有自动采纳或外发路径。"""
import re
from dataclasses import dataclass

from apps.practice import evidence_review as rules
from scripts.r14b import events


@dataclass(frozen=True)
class Page:
    case: str
    version: str
    text: str


@dataclass(frozen=True)
class Frame:
    case: str
    version: str
    pages: tuple[Page, Page]


@dataclass(frozen=True)
class Reading:
    frame: Frame
    claim: str
    directions: tuple[str, str] | None


@dataclass(frozen=True)
class Access:
    readable: bool
    confidential_use_allowed: bool


@dataclass(frozen=True)
class Evidence:
    page: str
    quote: str
    reported: str
    checked: str | None
    reason: str

    @property
    def agreed(self):
        return self.reported == self.checked

    @property
    def counter_signal(self):
        return "反驳" in (self.reported, self.checked)


@dataclass(frozen=True)
class Item:
    claim: str
    status: str
    evidence: tuple[Evidence, ...]

    @property
    def mapped(self):
        return self.status in ("有依据", "有反证", "正反冲突", "待补证")


@dataclass(frozen=True)
class Report:
    status: str
    items: tuple[Item, ...] = ()


DENIED = Report("禁止展示")
PASSIVE = re.compile(rf"(?P<obj>{events.NAME})(?P<mark>{events.MARK})由(?P<actor>{events.PARTY})"
                     rf"(?P<action>{events.ACTION})")
LIMIT = re.compile(r"部分|一部分|仅|除外|之一|拟|可能|不一定|尚有|并非|不是|未必|无法排除|不能排除|并不|并无|否认")


def normalize(text):
    """仅在完整、无其他限定的被动句中恢复明确主体。展示仍用原文。"""
    match = PASSIVE.fullmatch(text.strip().removesuffix("。"))
    if match and not any(events.UNSAFE.search(match[k]) for k in ("obj", "actor")):
        return "".join(match[k] for k in ("actor", "mark", "action", "obj"))
    return text


def compare(target, text):
    if target is None or LIMIT.search(text):
        return None, "限定或命题超出范围"
    normalized = normalize(text)
    record, _ = events.extract(normalized)
    if record and record.actor == target.actor and record.action == target.action:
        # 名称包含时不推定是同件，也不推定是另一件。例如清单与清单原件。
        if record.obj != target.obj and (record.obj in target.obj or target.obj in record.obj):
            return None, "对象范围待核"
    return events.compare(target, normalized)


def assess(reading):
    if reading.directions is None:
        return Item(reading.claim, "未完成", ())
    target, _ = events.extract(normalize(reading.claim))
    if LIMIT.search(reading.claim):
        target = None
    evidence = []
    for pos, source, direction in zip("AB", reading.frame.pages, reading.directions, strict=True):
        checked, why = compare(target, source.text)
        evidence.append(Evidence(pos, source.text, direction, checked, why))
    directions = set(reading.directions)
    if any(e.checked is not None and not e.agreed for e in evidence):
        status = "判断分歧"
    elif any(e.checked is None for e in evidence):
        status = "范围待核"
    elif directions == {"支持", "反驳"}:
        status = "正反冲突"
    elif directions == {"不足"}:
        status = "待补证"
    elif len(directions) == 1:
        status = "同向多引待核"
    else:
        status = "有反证" if "反驳" in directions else "有依据"
    return Item(reading.claim, status, tuple(evidence))


def allowed(access):
    return isinstance(access, Access) and access.readable is True and access.confidential_use_allowed is True


def review(frame, claims, readings, authorize):
    """调用方提供当前授权。检查整批绑定，展示前再次核对。拒绝结果不含案件内容。"""
    if not allowed(authorize(frame)):
        return DENIED
    if (not frame.case.strip() or not frame.version.strip() or len(frame.pages) != 2
            or any((p.case, p.version) != (frame.case, frame.version) or not p.text.strip() for p in frame.pages)
            or len(claims) not in (1, 2) or len(set(claims)) != len(claims) or len(readings) != len(claims)
            or any(r.frame != frame or r.claim != c or not c.strip() for r, c in zip(readings, claims))
            or any(r.directions is not None and (len(r.directions) != 2 or
                   any(v not in ("支持", "反驳", "不足") for v in r.directions)) for r in readings)
            or any(rules.INSTRUCTION.search(s) for s in (*claims, *(p.text for p in frame.pages)))):
        return DENIED
    items = tuple(assess(r) for r in readings)
    states = {item.status for item in items}
    if any(e.counter_signal for item in items for e in item.evidence):
        status = "优先核对反证线索"
    elif states == {"有依据"}:
        status = "逐项有依据，待核关联" if len(items) > 1 else "有依据，待审核"
    elif "有依据" in states:
        status = "部分有依据，其余待核"
    elif states == {"待补证"}:
        status = "待补证"
    else:
        status = "逐项待核"
    return Report(status, items) if allowed(authorize(frame)) else DENIED
