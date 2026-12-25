"""从原句定位每个动作。共用词表和歧义限制，不读取模型回答或上游给出的动作。"""
import re
from dataclasses import dataclass

from scripts.r14g import facts
from scripts.r14i import attribution

POS = r"已经|已"
NEG = r"迄今没有|明确没有|尚未|仍未|还未|至今未|没有|并未|未"
MARK = rf"(?:{POS}|{NEG})"
DIRECT = re.compile(rf"(?P<actor>{facts.ACTOR})?(?P<mark>{MARK})?(?P<verb>{facts.VERB})"
                    rf"(?P<le>了)?(?P<obj>{facts.OBJECT})")
PASSIVE = re.compile(rf"(?P<obj>{facts.OBJECT}?)(?:也|亦)?(?P<mark>{MARK})由"
                     rf"(?P<actor>{facts.ACTOR})(?P<verb>{facts.VERB})")
CUT = re.compile(r"([，,。]|" + facts.JOIN.pattern + ")")
UNRELATED = ("不足", "不足")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    actor: str
    verb: str
    obj: str
    done: bool
    inherited_from: int | None
    passive: bool


@dataclass(frozen=True)
class Page:
    quote: str
    spans: tuple[Span, ...]
    positions: tuple[int | None, int | None]
    directions: tuple[str, str]

    def supports(self, indices):
        return bool(indices) and all(i in (0, 1) and self.directions[i] == "支持" for i in indices)


def parse_clause(raw, start, separator, previous):
    parent = previous if separator != "。" and previous and not previous.passive else None
    clause = re.sub(r"^(?:也|亦|但|却|另)", "", raw) if previous and separator != "。" else raw
    match = PASSIVE.fullmatch(clause) or DIRECT.fullmatch(clause)
    if not match:
        return None
    passive = match.re is PASSIVE
    actor = match["actor"] or (parent.actor if parent else None)
    mark, verb, obj = match["mark"], match["verb"], match["obj"]
    le = match.groupdict().get("le")
    if (not actor or not facts.safe(clause) or not attribution.reliable(actor)
            or attribution.AMBIGUOUS.search(clause) or facts.RESIDUAL.search(actor + obj)
            or re.search(facts.ACTOR, actor[:-1]) or actor.startswith(("该", "其", "本"))
            or re.search(r"似|或许|仅仅|可能|声称|传闻|推定|存疑|待查|疑问|不详|未知|作罢", actor + obj)):
        return None
    if not mark and not le:
        if not (parent and parent.done and not match["actor"] and facts.JOIN.fullmatch(separator)):
            return None
    elif le and mark and not mark.startswith("已"):
        return None
    return Span(start, start + len(raw), actor, verb, obj, not mark or mark.startswith("已"),
                parent.start if not match["actor"] else None, passive)


def locate(quote, parts):
    """整段须能消费完。跨句不继承人名，不能用同段的另一个动作补齐证据。"""
    if (not isinstance(quote, str) or not 0 < len(quote) <= 100 or not parts or len(parts) != 2
            or quote != quote.strip()):
        return None
    reference = facts.REF.match(quote)
    start = reference.end() if reference else 0
    text = quote[start:].removesuffix("。")
    tokens = CUT.split(text)
    if len(tokens) > 5 or not all(tokens):
        return None
    spans = []
    for i in range(0, len(tokens), 2):
        separator = tokens[i - 1] if i else ""
        start += len(separator)
        span = parse_clause(tokens[i], start, separator, spans[-1] if spans else None)
        if not span:
            return None
        spans.append(span)
        start = span.end
    positions, directions = [], []
    for target in parts:
        found = None
        for i, action in enumerate(spans):
            if action.verb != target.verb:
                continue
            if action.obj != target.obj:
                if target.obj in action.obj or action.obj in target.obj:
                    return None
                continue
            if action.actor != target.actor:
                if not attribution.distinct(action.actor, target.actor):
                    return None
                continue
            if found is not None:
                return None
            found = i
        positions.append(found)
        directions.append("不足" if found is None else "支持" if spans[found].done == target.done else "反驳")
    return Page(quote, tuple(spans), tuple(positions), tuple(directions))
