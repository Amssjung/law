"""在已核验的两段原文上按明确版本引用追溯。所有结果只供复核。"""
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from scripts.r14f import recheck
from scripts.r14g import facts
from scripts.r14m import timeline as tl
from scripts.r14n import clarify

BOTH = (0, 1)
LOST, WITHDRAWN, FOREIGN = "失效", "撤回", "另号"
ORDER, EVENT, FORK = "记载时序待核", "发生日待核", "同项更正分叉"
MISSING, CROSS, ITEM = "缺少前版", "跨号引用", "事项不对应"
CYCLE, UNCLEAR, INVALID = "循环引用", "范围不明", "存在失效或撤回"
VERSION = r"V[1-9][0-9]{0,5}"
EDIT = re.compile(rf"更正版本({VERSION})为(.+)")
LOSS = re.compile(rf"(?:撤回版本({VERSION})|版本({VERSION})失效)")


@dataclass(frozen=True)
class Material:
    scope: tl.Scope
    key: str
    quote: str
    occurred: str = ""  # 独立登记的事项发生日，禁止用记录日期代填。


@dataclass(frozen=True)
class Bundle:
    task: tl.Task
    edition: int
    ticket: str
    materials: tuple[Material, ...]
    original_event: str = ""
    first_event: str = ""


@dataclass(frozen=True)
class Node:
    key: str
    parent: str
    kind: str
    quote: str
    recorded: str
    occurred: str
    slots: tuple[int, ...]
    actions: tuple[tl.Action, ...]
    opposite: tuple[int, ...]
    original_alert: bool | None = None
    original_notice: str = ""
    notice: str = ""


@dataclass(frozen=True)
class Item:
    # path 为无分叉的引用路径。出现任何阻断原因时不指定末版。
    path: tuple[str, ...]
    tip: str
    issues: tuple[tuple[str, str], ...]
    invalid: tuple[str, ...]
    counters: tuple[str, ...]
    source: tl.Action | None


@dataclass(frozen=True)
class Trace:
    scope: tl.Scope
    edition: int
    nodes: tuple[Node, ...]
    items: tuple[Item, Item]
    answers: tuple[clarify.Event, ...]
    original_status: str
    prior_status: str


def _day(stamp):
    if stamp:
        try:
            return date(*map(int, stamp.groups())).isoformat()
        except ValueError:
            pass
    return ""


def _valid_event(value, recorded):
    if not value:
        return True
    try:
        return date.fromisoformat(value).isoformat() == value and value <= recorded
    except ValueError:
        return False


def _read(doc, names, parts):
    text = doc.quote
    ref = facts.REF.match(text)
    stamp = tl.STAMP.match(text, ref.end()) if ref else None
    start = stamp.end() if stamp else ref.end() if ref else 0
    body = text[start:].removesuffix("。")

    def node(kind, parent="", slots=(), actions=(), opposite=()):
        return Node(doc.key, parent, kind, text, _day(stamp), doc.occurred, slots, actions, opposite)

    if not ref:
        return node(tl.UNKNOWN, slots=BOTH)
    if ref[0] != doc.scope.reference:
        return node(FOREIGN)
    if loss := LOSS.fullmatch(body):
        return node(WITHDRAWN if loss[1] else LOST, loss[1] or loss[2])
    if edit := EDIT.fullmatch(body):
        entry = tl.action(edit[2], start + edit.start(2), names)
        if entry:
            for i, part in enumerate(parts):
                if entry.key == part.key:
                    return node(tl.CHANGE, edit[1], (i,), (entry,), (i,) if entry.done != part.done else ())
        return node(tl.UNKNOWN, edit[1], BOTH)
    return node(tl.UNKNOWN, slots=BOTH)


def _item(slot, nodes, parts):
    by_key = {n.key: n for n in nodes}
    children = defaultdict(list)
    issues, invalid = set(), set()
    root = by_key["V1"]
    if not _valid_event(root.occurred, root.recorded):
        issues.add((root.key, EVENT))
    for n in nodes:
        if n.kind in (tl.PLAIN, FOREIGN):
            continue
        target = by_key.get(n.parent)
        if n.kind == tl.UNKNOWN:
            issues.add((n.key, UNCLEAR))
            continue
        loss = n.kind in (WITHDRAWN, LOST)
        known = target and target.kind in (tl.PLAIN, tl.CHANGE)
        if loss:
            if known and slot not in target.slots:
                continue
        elif slot not in n.slots:
            # 更正的动作与引用的前版不同，不能把任何一方视为已厘清。
            if known and target.kind == tl.CHANGE and slot in target.slots:
                issues.add((n.key, ITEM))
            continue
        if not known:
            issues.add((n.key, CROSS if target and target.kind == FOREIGN else MISSING))
            continue
        if slot not in target.slots:
            issues.add((n.key, ITEM))
            continue
        ordered = bool(target.recorded and n.recorded and n.recorded > target.recorded)
        if not ordered:
            issues.add((n.key, ORDER))
        if loss:
            if ordered:
                invalid.add(target.key)
                issues.add((n.key, INVALID))
            continue
        children[target.key].append(n.key)
        if not _valid_event(n.occurred, n.recorded) or n.occurred != target.occurred:
            issues.add((n.key, EVENT))
    # 不能只从根向下遍历，孤立的循环或缺页也要留给人核对。
    for n in nodes:
        if n.kind != tl.CHANGE or slot not in n.slots:
            continue
        current, seen = n, set()
        while current and current.kind == tl.CHANGE and slot in current.slots:
            if current.key in seen:
                issues.add((n.key, CYCLE))
                break
            seen.add(current.key)
            current = by_key.get(current.parent)
        if invalid.intersection(seen) or (current and current.key in invalid):
            invalid.add(n.key)
    for parent, links in children.items():
        if len(links) > 1:
            issues.add((parent, FORK))
    path = ["V1"]
    # V1 没有前版，其他版本只能显式引用一个前版，孤立环不可能从 V1 到达。
    while len(children[path[-1]]) == 1:
        path.append(children[path[-1]][0])
    tip = "" if issues else path[-1]
    counters = tuple(n.key for n in nodes if slot in n.opposite)
    source = None
    if tip == "V1" and not counters:
        source = next(a for a in root.actions if a.key == parts[slot].key)
    return Item(tuple(path), tip, tuple(sorted(issues)), tuple(sorted(invalid)), counters, source)


def _build(bundle, view):
    task = bundle.task
    report = view.report
    check = report.check
    bound = (report.previous.baseline.original.task if report.previous else report.supplemental[0].task)
    if (bound != task or check.relation != tl.LINKED or len(check.affected) != 1
            or type(bundle.edition) is not int or bundle.edition < 1
            or not isinstance(bundle.materials, tuple) or len(bundle.materials) > 64
            or not all(isinstance(x, str) for x in (bundle.original_event, bundle.first_event))):
        return None
    names = tl.registry(task)
    parts = tl.targets(task, names)
    first = next(i for i, r in enumerate(check.records) if r.kind == tl.PLAIN)
    nodes = []
    for index, key, parent, occurred in ((first, "V1", "", bundle.original_event),
                                         (1 - first, "V2", "V1", bundle.first_event)):
        record = check.records[index]
        slots = tuple(i for i in BOTH if record.directions[i] in ("支持", "反驳"))
        if key == "V1" and slots != BOTH:
            return None
        opposite = tuple(i for i in slots if record.directions[i] == "反驳")
        nodes.append(Node(key, parent, record.kind, record.text, record.day, occurred, slots, record.actions,
                          opposite, view.original.original_alerts[index], view.original.notices[index],
                          report.notices[index]))
    used = {"V1", "V2"}
    for doc in bundle.materials:
        if (not isinstance(doc, Material) or doc.scope != task.scope
                or not isinstance(doc.key, str) or not re.fullmatch(VERSION, doc.key) or doc.key in used
                or not isinstance(doc.occurred, str) or not isinstance(doc.quote, str)
                or not doc.quote.strip() or len(doc.quote) > 100
                or recheck.review.rules.INSTRUCTION.search(doc.quote) or recheck.semantics.INJECTION.search(doc.quote)):
            return None
        used.add(doc.key)
        nodes.append(_read(doc, names, parts))
    # 版本号只稳定展示次序。关联与记录先后由原文的引用和日期决定。
    ordered = tuple(sorted(nodes, key=lambda n: int(n.key[1:])))
    items = tuple(_item(i, ordered, parts) for i in BOTH)
    return Trace(task.scope, bundle.edition, ordered, items, view.history, view.original.status, report.status)


def trace(session, bundle, current):
    """仅接受原审核会话与调用方当前整批快照。交付前再核对补问、授权和材料。"""
    if not isinstance(session, clarify.Session) or not isinstance(bundle, Bundle):
        return None
    view = session.view()
    if not view or view.ticket != bundle.ticket or current() != bundle:
        return None
    result = _build(bundle, view)
    return result if current() == bundle and session.view() is view else None
