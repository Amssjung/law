"""从本案已确认的名称、事项编号和两段原文提取记录。日期只用于核对顺序。"""
import re
from dataclasses import dataclass
from datetime import date

from scripts.r14d import panel
from scripts.r14g import facts
from scripts.r14i import attribution

PLAIN, CHANGE, VOID, GAP, UNKNOWN = "记录", "更正", "撤回", "缺证", "待核"
CLEAR, LINKED, HISTORY, RETRACTED = "无跨段变化", "同项更正", "先后记载不同", "同号撤回"
SEPARATE, ORDER, UNBOUND = "另号材料", "时间关系待核", "关联范围待核"
STAMP = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日，")
ACTION = re.compile(rf"(?P<mark>{facts.MARK})?(?P<verb>{facts.VERB})(?P<le>了)?(?P<obj>{facts.OBJECT})")
MISSING = re.compile(r"(?:未见|未查到|未找到)(.+)的(?:记录|凭证)")


@dataclass(frozen=True)
class Party:
    key: str
    name: str
    role: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scope:
    case: str
    version: str
    goal: str
    reference: str
    parties: tuple[Party, ...]


@dataclass(frozen=True)
class Task(panel.Task):
    scope: Scope


@dataclass(frozen=True)
class Action:
    party: str
    name: str
    verb: str
    obj: str
    done: bool | None
    start: int
    end: int

    @property
    def key(self):
        return self.party, self.verb, self.obj

    @property
    def text(self):
        return self.name + ("已" if self.done else "未") + self.verb + self.obj


@dataclass(frozen=True)
class Record:
    text: str
    reference: str
    day: str
    kind: str
    actions: tuple[Action, ...]
    directions: tuple[str, str]
    problem: str = ""


@dataclass(frozen=True)
class Check:
    records: tuple[Record, Record]
    relation: str
    affected: tuple[int, ...]
    # 只标可供人工回查的原句。异议、时序变化和范围不明的旧项不得作当前支持。
    usable: tuple[tuple[int, ...], tuple[int, ...]]
    counters: tuple[bool, bool]


def registry(task):
    """每次从本次任务构建。重名、简称碰撞、角色不唯一均不能进入核对。"""
    if not isinstance(task, Task) or not isinstance(task.scope, Scope):
        return None
    scope = task.scope
    if ((scope.case, scope.version, scope.goal) != (task.frame.case, task.frame.version, task.claim)
            or not isinstance(task.frame.pages, tuple) or len(task.frame.pages) != 2
            or any((p.case, p.version) != (scope.case, scope.version) for p in task.frame.pages)
            or not isinstance(scope.reference, str) or not facts.REF.fullmatch(scope.reference)
            or not isinstance(scope.parties, tuple) or not 1 <= len(scope.parties) <= 8):
        return None
    names, ids = {}, set()
    for party in scope.parties:
        if (not isinstance(party, Party) or not isinstance(party.key, str) or not party.key.strip()
                or party.key in ids or not isinstance(party.aliases, tuple) or len(party.aliases) > 8
                or party.role not in ("甲方", "乙方", "丙方", "丁方")
                or not isinstance(party.name, str) or not re.fullmatch(facts.ACTOR, party.name)):
            return None
        ids.add(party.key)
        for name in (party.name, party.role, *party.aliases):
            if (not isinstance(name, str) or not re.fullmatch(r"[\u4e00-\u9fff]{2,16}", name)
                    or name in names or not attribution.reliable(name) or facts.JOIN.search(name)
                    or (name != party.role and re.fullmatch(r"[甲乙丙丁]方", name))
                    or (name != "曾某" and facts.RESIDUAL.search(name))
                    or (not facts.safe(name) and not (
                        name == party.name and name.count("月") == 1 and facts.safe(name.replace("月", ""))))):
                return None
            names[name] = party.key
    return names


def action(raw, start, names, *, missing=False):
    # 只允许完整登记名出现在主语槽。动作与对象须完整匹配，不在原文中全局替换。
    found = []
    for name, key in names.items():
        if not raw.startswith(name):
            continue
        m = ACTION.fullmatch(raw[len(name):])
        if not m:
            continue
        mark, le, obj = m["mark"], m["le"], m["obj"]
        if (not facts.safe(obj) or (obj != "说明书" and facts.RESIDUAL.search(obj))
                or attribution.AMBIGUOUS.search(obj) or (le and mark and not mark.startswith("已"))
                or missing != (not mark and not le)):
            continue
        done = None if missing else bool(not mark or mark.startswith("已"))
        found.append(Action(key, name, m["verb"], obj, done, start, start + len(raw)))
    return found[0] if len(found) == 1 else None


def targets(task, names):
    if not names:
        return None
    texts = facts.JOIN.split(task.claim)
    if len(texts) != 2:
        return None
    parts = tuple(action(text, 0, names) for text in texts)
    if not all(parts) or parts[0].key == parts[1].key:
        return None
    return parts


def parse(text, names, parts):
    ref = facts.REF.match(text)
    reference = ref[0] if ref else ""
    start = len(reference)
    stamp = STAMP.match(text, start)
    day = ""

    def unknown(reason):
        return Record(text, reference, day, UNKNOWN, (), ("待核", "待核"), reason)

    if stamp:
        try:
            day = date(*map(int, stamp.groups())).isoformat()
        except ValueError:
            return unknown("日期无效")
        start = stamp.end()
    body = text[start:].removesuffix("。")
    if body == "撤回本编号全部记录":
        return Record(text, reference, day, VOID, (), ("不足", "不足"))
    kind = PLAIN
    if body.startswith("更正为"):
        kind, body, start = CHANGE, body[3:], start + 3
    elif gap := MISSING.fullmatch(body):
        kind, body, start = GAP, gap[1], start + gap.start(1)
    pieces = body.split("，")
    if len(pieces) > (2 if kind == PLAIN else 1):
        return unknown("事项数量或限定范围不清")
    actions = []
    for piece in pieces:
        entry = action(piece, start, names, missing=kind == GAP)
        if not entry:
            return unknown("主体、范围或状态未能唯一对应")
        actions.append(entry)
        start += len(piece) + 1
    if len({a.key for a in actions}) != len(actions):
        return unknown("同一事项有多条记载")
    directions = []
    for part in parts:
        if any(a.party == part.party and a.verb == part.verb and a.obj != part.obj
               and (a.obj in part.obj or part.obj in a.obj) for a in actions):
            return unknown("对象范围重叠")
        hit = next((a for a in actions if a.key == part.key), None)
        directions.append("不足" if not hit or hit.done is None else "支持" if hit.done == part.done else "反驳")
    return Record(text, reference, day, kind, tuple(actions), tuple(directions))


def relate(records, reference):
    a, b = records
    if any(r.problem or not r.reference for r in records) or not any(r.reference == reference for r in records):
        return UNBOUND, (0, 1)
    if a.reference != b.reference:
        return SEPARATE, ()
    edits = [r for r in records if r.kind in (CHANGE, VOID)]
    if edits:
        if len(edits) != 1:
            return UNBOUND, (0, 1)
        edit = edits[0]
        original = a if edit is b else b
        if original.kind != PLAIN:
            return UNBOUND, (0, 1)
        if edit.kind == VOID:
            affected = (0, 1)
        else:
            affected = tuple(i for i in (0, 1) if edit.directions[i] != "不足" and original.directions[i] != "不足")
            if len(affected) != 1:
                return UNBOUND, (0, 1)
        if not original.day or not edit.day or edit.day <= original.day:
            return ORDER, (0, 1)
        return (RETRACTED if edit.kind == VOID else LINKED), affected
    opposed = tuple(i for i in (0, 1) if {a.directions[i], b.directions[i]} == {"支持", "反驳"})
    if opposed:
        if not a.day or not b.day or a.day == b.day:
            return ORDER, (0, 1)
        return HISTORY, opposed
    return CLEAR, ()


def assess(task):
    names = registry(task)
    parts = targets(task, names)
    if not parts:
        return None
    ref = task.scope.reference
    records = tuple(parse(p.text, names, parts) for p in task.frame.pages)
    relation, affected = relate(records, ref)
    usable = tuple(tuple(i for i, d in enumerate(r.directions)
                         if r.reference == ref and r.kind == PLAIN and i not in affected and d == "支持")
                   for r in records)
    counters = tuple(r.reference == ref and "反驳" in r.directions for r in records)
    return Check(records, relation, affected, usable, counters)
