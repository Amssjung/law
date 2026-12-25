"""评分后的独立提示。整篇待核时，可另列后句中的相反措辞，不创建引用或支持。"""
import re
from dataclasses import dataclass

from scripts.r14m import timeline as tl
from scripts.r14o import history as h
from scripts.r14p import review

LIMIT = re.compile(r"[“”「」【】！？：；]|据|听|传|转述|引述|可能|打算|计划|考虑|条件|要求|讨论|举例|"
                   r"例如|草稿|假如|如果|若|希望|预计|推测|请|提议|撤回|作废|失效|如下|否认|尚无|错误示例")


@dataclass(frozen=True)
class Lead:
    key: str
    slot: int
    quote: str
    start: int
    end: int


def _find(trace, task):
    names = tl.registry(task)
    parts = tl.targets(task, names)
    for node in trace.nodes:
        if node.kind != tl.UNKNOWN or not node.recorded or not node.quote.startswith(task.scope.reference):
            continue
        stamp = tl.STAMP.match(node.quote, len(task.scope.reference))
        body = node.quote[stamp.end():].removesuffix("。")
        if body.count("。") != 1:
            continue
        title, text = body.split("。")
        if not title or LIMIT.search(title) or review.RISK.search(title):
            continue
        raw = text.split("；")
        if len(raw) > 2:
            continue
        start = stamp.end() + len(title) + 1
        readings = []
        for clause in raw:
            piece = review._clause(clause, start, node, names, parts)
            if not piece or not re.fullmatch(h.VERSION, piece.parent):
                break
            slot, = piece.slots
            if not any(n.key == piece.parent and n.kind in (tl.PLAIN, tl.CHANGE)
                       and slot in n.slots and n.recorded and n.recorded < piece.recorded for n in trace.nodes):
                break
            readings.append(piece)
            start += len(clause) + 1
        if len({p.slots for p in readings}) != len(raw):
            continue
        for piece in readings:
            if piece.opposite and piece.key not in trace.items[piece.slots[0]].counters:
                action, = piece.actions
                yield Lead(piece.key, piece.slots[0], piece.quote, action.start, action.end)


def inspect(session, bundle, current):
    result = review.trace(session, bundle, current)
    if not result:
        return None
    candidates = tuple(_find(result, bundle.task))
    if current() != bundle:
        return None
    view = session.view()
    if view and view.ticket == bundle.ticket:
        return result, candidates
    return None
