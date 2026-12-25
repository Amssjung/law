"""单次离线审核。原始判读只生成一次，人工答复仅解释被问到的原文位置。"""
from dataclasses import dataclass, replace
from threading import Lock
from uuid import uuid4

from scripts.r14c import review as access
from scripts.r14f import recheck
from scripts.r14g import handoff
from scripts.r14m import review, timeline as tl

TERMS = ("经办人", "经手人", "承办人")
CONFIRM, OTHER, UNSURE, DECLINE = "确认指向", "其他主体", "无法确定", "暂不回答"
WITHDRAW, REOPEN = "撤回确认", "重新回答"


@dataclass(frozen=True)
class Access(access.Access):
    reviewer: str
    can_confirm: bool
    generation: int  # 授权提供方在撤销、恢复或改派时递增。


@dataclass(frozen=True)
class Question:
    page: int
    quote: str
    start: int
    end: int
    choices: tuple[tuple[str, str, str], ...]

    @property
    def term(self):
        return self.quote[self.start:self.end]

    def prompt(self):
        return (f"{'AB'[self.page]} 段原文　{self.quote}\n"
                f"这句话中“{self.term}”所述的动作明确指向本案哪一主体？\n"
                "只确认这一处的指向。若只知任职单位，请选无法确定。不能据此确认授权、履行或责任。")


@dataclass(frozen=True)
class Event:
    revision: int
    reviewer: str
    generation: int
    source: Question
    decision: str
    party: str
    check: tl.Check
    notices: tuple[str, str]


@dataclass(frozen=True)
class View:
    ticket: str
    question: Question | None
    original: review.Report
    report: review.Report
    history: tuple[Event, ...]


def locate(task, check, parts):
    """在不知道模型观点、选项答案和题号的情况下，验证唯一一处可问的称谓。"""
    if check.relation != tl.UNBOUND:
        return None
    ref = task.scope.reference
    for page, edit in enumerate(check.records):
        base = check.records[1 - page]
        if (edit.kind != tl.UNKNOWN or base.kind != tl.PLAIN or not base.day or not edit.day
                or edit.reference != ref or base.reference != ref or base.problem
                or sum(p.text.count(word) for p in task.frame.pages for word in TERMS) != 1):
            continue
        stamp = tl.STAMP.match(edit.text, len(ref))
        if not stamp or not edit.text.startswith("更正为", stamp.end()):
            continue
        start = stamp.end() + len("更正为")
        raw = edit.text[start:].removesuffix("。")
        entry = tl.action(raw, start, dict.fromkeys(TERMS, "待确认"))
        if not entry or not any(
                (p.verb, p.obj) == (entry.verb, entry.obj) and p.key in {a.key for a in base.actions}
                for p in parts):
            continue
        choices = tuple((p.key, p.name, p.role) for p in task.scope.parties)
        return Question(page, edit.text, start, start + len(entry.name), choices)
    return None


def _bind(original, source, party, parts):
    # 仅重读这一条更正，另一段沿用原来的解析结果。姓名表和两段文字均保持原样。
    page = source.page
    base = original.check.records[1 - page]
    edit = tl.parse(source.quote, {source.term: party}, parts)
    if (edit.kind != tl.CHANGE or len(edit.actions) != 1
            or edit.actions[0].start != source.start or edit.actions[0].party != party):
        return None
    records = (base, edit) if page else (edit, base)
    relation, affected = tl.relate(records, base.reference)
    usable = list(original.check.usable)
    if relation == tl.LINKED:
        usable[1 - page] = tuple(i for i, d in enumerate(base.directions) if d == "支持" and i not in affected)
    counters = list(original.check.counters)
    counters[page] = "反驳" in edit.directions
    check = tl.Check(records, relation, affected, tuple(usable), tuple(counters))
    notices = list(original.notices)
    if counters[page]:
        notices[page] = review.MATCH
    status = handoff.COUNTER if any(counters) else original.status
    return replace(original, check=check, notices=tuple(notices), status=status)


class Session:
    """只接收本轮已核验的模型回执。当前授权由调用方实时提供，答复不能指定审核人。"""

    def __init__(self, task, current, ask, *, reverse_parts=False):
        self._task, self._current = task, current
        self._lock = Lock()
        self._closed = False
        self._grant = None
        if not self._permitted():
            raise PermissionError("无权发起本轮核对")
        names = tl.registry(task)
        self._parts = tl.targets(task, names)
        if not self._parts or any(word in names for word in TERMS):
            raise ValueError("本案主体或称谓登记不明确")
        original = review.execute(task, self._authorized, ask, reverse_parts=reverse_parts)
        if not original or not self._permitted():
            raise ValueError("本轮回执或授权无效")
        self._source = locate(task, original.check, self._parts)
        self._view = View(uuid4().hex, self._source, original, original, ())

    def _authorized(self):
        task, grant = self._current()
        if (self._closed or task != self._task or not isinstance(grant, Access)
                or not access.allowed(grant) or grant.can_confirm is not True
                or not isinstance(grant.reviewer, str) or not grant.reviewer.strip()
                or type(grant.generation) is not int or grant.generation < 1
                or self._grant not in (None, grant)):
            self._closed = True
            return self._task, access.Access(False, False)
        self._grant = grant
        return task, grant

    def _permitted(self):
        return not self._closed and recheck.permitted(self._task, self._authorized)

    def view(self):
        with self._lock:
            return self._view if self._permitted() else None

    def respond(self, ticket, decision, party=""):
        """一次只接受当前问题的一次回答。撤回恢复原判，须由审核人主动选择再答。"""
        with self._lock:
            view = self._view
            if (not self._permitted() or not self._source or type(ticket) is not str or ticket != view.ticket
                    or type(decision) is not str or type(party) is not str or (decision != CONFIRM and party)):
                return None
            report, question = view.original, None
            if view.question:
                if decision == CONFIRM:
                    if party not in {key for key, _, _ in self._source.choices}:
                        return None
                    report = _bind(view.original, self._source, party, self._parts)
                    if not report:
                        return None
                elif decision not in (OTHER, UNSURE, DECLINE):
                    return None
            elif view.history[-1].decision == CONFIRM:
                if decision != WITHDRAW:
                    return None
            elif decision == REOPEN:
                question = self._source
            else:
                return None
            event = Event(len(view.history) + 1, self._grant.reviewer, self._grant.generation, self._source, decision, party,
                          report.check, report.notices)
            updated = View(uuid4().hex, question, view.original, report, (*view.history, event))
            if not self._permitted():
                return None
            self._view = updated
            return updated
