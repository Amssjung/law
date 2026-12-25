"""逐句核对追加材料。只在能回查原句、唯一分项和明确前版时建立版本关系。"""
import re
from dataclasses import dataclass, replace
from datetime import date

from scripts.r14m import timeline as tl
from scripts.r14o import history as h

NOTICE = "停用通知又有变动，效力待核"
AMBIGUOUS = "指代没有唯一前版"
DAY = r"[0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日"
LINK = re.compile(rf"(?:(?:现)?(?:把|将)?(?:版本)?(?P<ref>{h.VERSION}|{DAY}|上次)"
                  rf"(?:的记载|的记录|那份)?(?:更正为|改为|订正为)|更正版本(?P<direct>{h.VERSION})为)"
                  r"(?P<text>.+)")
EVENT = re.compile(rf"(.+?)（发生日({DAY})）")
CANCEL = re.compile(rf"(?:撤回|撤销)(?:此前的)?({h.VERSION})(失效|撤回)通知(?:，原材料另行核实)?")
# 只接受完整的核对说明或勘误标题。不能从跨句转述、条件、拟议中截取“改为”后的肯否。
LEAD = re.compile(r"(?:经(?:双方)?(?:核对|复核)|(?:原件|记录|底单)核对完毕|"
                  r"(?:复查|核对|查看)(?:了|过)?[\u4e00-\u9fff]{0,4}(?:底单|原件|清单|回单)|"
                  r"(?:仓库|档案室)?(?:只)?(?:找到|查到)[一两三]份(?:回单|原件|底单)|"
                  r"[一两三多]处(?:笔误|错误)(?:一并)?(?:订正|更正)|[\u4e00-\u9fff]{1,6}一栏有误)")
RISK = re.compile(r"称|说|拟|若|否认|计划|转述|要求|建议|暂|未|不|待|假设|可能|考虑|有意|听闻")
NOTICES = (h.LOST, h.WITHDRAWN)


@dataclass(frozen=True)
class Reference:
    key: str
    slot: int
    phrase: str
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class Trace(h.Trace):
    references: tuple[Reference, ...]


def _date(text):
    try:
        return date(*map(int, re.split("[年月日]", text)[:3])).isoformat()
    except ValueError:
        return ""


def _clause(raw, start, node, names, parts):
    m = LINK.fullmatch(raw)
    if not m:
        return None
    content, day = m["text"], node.occurred
    start += m.start("text")
    if content.startswith("“") and content.endswith("”"):
        start += 1
        content = content[1:-1]
    if event := EVENT.fullmatch(content):
        content, parsed = event[1], _date(event[2])
        # 日期有误也保留原句的反证，不能据此续接为可用末版。
        day = parsed if parsed and (not day or parsed == day) else event[2]
    action = tl.action(content, start, names)
    if not action:
        return None
    for slot, part in enumerate(parts):
        if action.key == part.key:
            return replace(node, parent=m["ref"] or m["direct"], occurred=day, kind=tl.CHANGE,
                           slots=(slot,), actions=(action,), opposite=(slot,) if action.done != part.done else ())
    return None


def _pieces(node, scope, names, parts):
    if node.kind != tl.UNKNOWN or not node.quote.startswith(scope.reference):
        return (node,)
    stamp = tl.STAMP.match(node.quote, len(scope.reference))
    if not stamp:
        return (node,)
    start = stamp.end()
    body = node.quote[start:].removesuffix("。")
    if cancel := CANCEL.fullmatch(body):
        return (replace(node, parent=cancel[1], kind=h.WITHDRAWN, slots=()),)
    lead = re.match(r"([^，。；]+)[，。]", body)
    topic = ""
    if lead:
        title = lead[1]
        if title.startswith("关于") and len(title) > 2:
            topic = title[2:]
        elif not LEAD.fullmatch(title) or RISK.search(title):
            return (node,)
        start += lead.end()
        body = body[lead.end():]
    sentences = body.split("；")
    if len(sentences) > 2:
        return (node,)
    result = []
    for raw in sentences:
        part = _clause(raw, start, node, names, parts)
        if topic and (not part or part.actions[0].obj != topic):
            return (node,)
        result.append(part)
        start += len(raw) + 1
    if not all(result) or len({p.slots for p in result if p}) != len(result):
        # 两条分项里有一条主体不明或重复更正同一项，整版待核，明确的相反原句仍可见。
        if len(sentences) == 2 and all(LINK.fullmatch(s) for s in sentences):
            actions = tuple(a for p in result if p for a in p.actions)
            opposite = tuple(sorted({i for p in result if p for i in p.opposite}))
            return (replace(node, actions=actions, opposite=opposite),)
        return (node,)
    return tuple(result)


def _resolve(groups):
    """同一案内编号、同一项、原文所指的记载日。上次、重日或有未知候选时保留歧义。"""
    refs, resolved = [], {}
    for key, pieces in groups.items():
        result = []
        for node in pieces:
            if node.kind == tl.CHANGE and not re.fullmatch(h.VERSION, node.parent):
                slot, = node.slots
                day = _date(node.parent)
                candidates = tuple(k for k, values in groups.items() if k != key and day and any(
                    n.recorded == day and n.kind in (tl.PLAIN, tl.CHANGE, tl.UNKNOWN) and slot in n.slots
                    for n in values))
                refs.append(Reference(key, slot, node.parent, candidates))
                parent = candidates[0] if len(candidates) == 1 else ""
                if parent and groups[parent][0].kind == tl.UNKNOWN:
                    parent = ""
                node = replace(node, parent=parent)
            result.append(node)
        resolved[key] = tuple(result)
    return resolved, tuple(refs)


def _reversals(groups):
    """再次变动只增加复核原因。首份停用通知保留，不能通过奇偶次数推断恢复。"""
    result = {}
    for key, (n, *_) in groups.items():
        if n.kind not in NOTICES:
            continue
        target = groups.get(n.parent, ())
        named = re.search(r"(失效|撤回)通知", n.quote)
        if named and (not target or named[1] != target[0].kind):
            result[key] = (h.BOTH, h.UNCLEAR)
            continue
        if not target or target[0].kind not in NOTICES:
            continue
        seen, cursor = {key}, n
        while target and target[0].kind in NOTICES:
            parent = target[0]
            if parent.key in seen:
                result[key] = (h.BOTH, h.CYCLE)
                break
            if not parent.recorded or not cursor.recorded or cursor.recorded <= parent.recorded:
                result[key] = (h.BOTH, h.ORDER)
                break
            seen.add(parent.key)
            cursor, target = parent, groups.get(parent.parent, ())
        else:
            if target and target[0].kind in (tl.PLAIN, tl.CHANGE):
                result[key] = (tuple(i for p in target for i in p.slots), NOTICE)
            else:
                result[key] = (h.BOTH, h.UNCLEAR)
    return result


def _project(slot, groups, reversals, parts):
    # 每项独立复用上一轮的分叉、时序、失效及跨号核验。一个版本的两项可分别指向不同前版。
    nodes, extra = [], set()
    for key, pieces in groups.items():
        if key in reversals:
            slots, reason = reversals[key]
            if slot in slots:
                extra.add((key, reason))
            continue
        node = next((n for n in pieces if slot in n.slots), pieces[0])
        if node.kind == tl.CHANGE:
            if not node.parent and slot in node.slots:
                extra.add((key, AMBIGUOUS))
            if slot not in node.slots and len(groups.get(node.parent, ())) > 1:
                # 前版同时含两项，本次只改了另一项。保留版本占位以供后续撤回核对。
                node = replace(node, kind=tl.PLAIN)
        nodes.append(node)
    item = h._item(slot, nodes, parts)
    if not extra:
        return item
    issues = {(k, why) for k, why in item.issues if why != h.MISSING or (k, AMBIGUOUS) not in extra}
    return replace(item, tip="", source=None, issues=tuple(sorted(issues | extra)))


def trace(session, bundle, current):
    before = h.trace(session, bundle, current)
    if not before:
        return None
    names = tl.registry(bundle.task)
    parts = tl.targets(bundle.task, names)
    groups = {node.key: _pieces(node, before.scope, names, parts) for node in before.nodes}
    groups, refs = _resolve(groups)
    reversals = _reversals(groups)
    items = tuple(_project(i, groups, reversals, parts) for i in h.BOTH)
    nodes = tuple(n for pieces in groups.values() for n in pieces)
    result = Trace(before.scope, before.edition, nodes, items, before.answers,
                   before.original_status, before.prior_status, refs)
    if current() != bundle:
        return None
    view = session.view()
    return result if view and view.ticket == bundle.ticket else None
