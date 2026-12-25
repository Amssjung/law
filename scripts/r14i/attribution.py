"""在同一段内逐个动作核对主体。原文、命题以外没有其他输入。"""
import re
from dataclasses import dataclass

from scripts.r14g import facts
from scripts.r14h import routing

AMBIGUOUS = re.compile(r"其|该|另一|双方|各自|两家|我方|代理|代办|代签|代交|委托人|指派|代表|受命|共同|"
                       r"转述|负责|疑似|据悉|听闻|除非|据此|转告|提到|以下简称|简称|自称")
GAP = re.compile(r"(?:尚未查到|未查到|未见|未找到)(.+?)的(?:记录|凭证)")
CONDITIONAL = re.compile(r"(?:若|如果)(?:获批准|取得许可|审核通过|审批通过|验收通过)才(.+)")
UNMARKED = re.compile(rf"({facts.OBJECT}?)由({facts.ACTOR})({facts.VERB})")
PENDING = "准备办理或状态待核，未确认履行"
UNCONFIRMED = "只明示经手人，未明示完成状态"


@dataclass(frozen=True)
class Action:
    source: str
    actor: str
    verb: str
    obj: str
    done: bool | None
    basis: str


@dataclass(frozen=True)
class Page(facts.Page):
    actions: tuple[Action, ...] = ()


def reliable(actor):
    return not (AMBIGUOUS.search(actor) or re.search("与|和|及|据|替|帮|让|请|的|又|被|代|本", actor))


def distinct(a, b):
    """只认原名。包含关系、角色与姓名混用不猜别名。"""
    return (a not in b and b not in a and
            bool(re.fullmatch("[甲乙丙丁]方", a)) == bool(re.fullmatch("[甲乙丙丁]方", b)))


def split(claim):
    if not facts.safe(claim) or AMBIGUOUS.search(claim) or not re.fullmatch(r"[\u4e00-\u9fff]+", claim):
        return None
    parts = facts.split(claim)
    if parts:
        return parts if reliable(parts[0].actor) else None
    pieces = facts.JOIN.split(claim)
    if len(pieces) != 2:
        return None
    a, b = (facts.parse(piece) for piece in pieces)
    if (not a or not b or not reliable(a.actor) or not reliable(b.actor)
            or not distinct(a.actor, b.actor)):
        return None
    return a, b


def read_action(source, previous, joined):
    clause = re.sub(r"^(?:也|亦|但|却|另|并(?!未|非|不))", "", source) if previous else source
    if AMBIGUOUS.search(clause):
        return None
    for pattern, basis in ((GAP, "未找到记录，不能确定是否履行"), (CONDITIONAL, "附条件，不能确定是否履行")):
        match = pattern.fullmatch(clause)
        if match and previous and "由" not in previous.source:
            body = match[1]
            action = re.fullmatch(rf"({facts.VERB})({facts.OBJECT})", body)
            if action and facts.safe(body) and not facts.RESIDUAL.search(action[2]):
                return Action(source, previous.actor, *action.groups(), None, basis)
            return None
    if not facts.safe(clause):
        return None
    record = facts.parse(clause, evidence=True)
    basis = "原文明示主体"
    if record is None and previous and previous.done is not None and "由" not in previous.source:
        parent = facts.Fact(previous.actor, previous.verb, previous.obj, previous.done)
        record = facts.parse(clause, parent, inherit_done=joined, evidence=True)
        basis = "同段紧邻动作省略同一主体"
    if record and reliable(record.actor):
        return Action(source, record.actor, record.verb, record.obj, record.done, basis)
    match = UNMARKED.fullmatch(clause)
    if match and reliable(match[2]) and not facts.RESIDUAL.search(match[1]):
        return Action(source, match[2], match[3], match[1], None, UNCONFIRMED)
    return None


def direction(target, actions):
    matches = []
    for item in actions:
        if item.verb != target.verb:
            continue
        if item.obj != target.obj:
            if item.obj in target.obj or target.obj in item.obj:
                return None, "对象范围待核"
            continue
        if item.actor != target.actor and not distinct(item.actor, target.actor):
            return None, "主体别名或身份待核"
        matches.append(item)
    own = [item for item in matches if item.actor == target.actor]
    if len(own) > 1:
        return None, "本段同一动作有多条记载"
    if not own:
        if matches:
            return "不足", f"该动作主体为{matches[0].actor}，不能归于{target.actor}"
        return "不足", "本段无对应动作与对象"
    item = own[0]
    if item.done is None:
        return (None if item.basis == UNCONFIRMED else "不足"), item.basis
    return ("支持" if item.done == target.done else "反驳"), f"{item.actor}的动作和对象对应，核对肯否方向"


def check(parts, quote):
    unknown = Page(quote, None, (None, None), ("主体、限定或范围待核",) * 2)
    if not isinstance(quote, str) or len(quote) > 100:
        return unknown
    text = quote.strip().removesuffix("。")
    ref = facts.REF.match(text)
    if ref:
        text = text[ref.end():]
    joined = not re.search("[，,]", text)
    pieces = facts.JOIN.split(text) if joined else re.split("[，,]", text)
    if len(pieces) > 2 or not all(pieces):
        return unknown
    actions = []
    for piece in pieces:
        action = read_action(piece, actions[0] if actions else None, joined)
        if not action and actions and "由" not in actions[0].source:
            for part in parts:
                if part.actor == actions[0].actor and piece in (
                        "准备" + part.verb + part.obj, part.obj + part.verb + "情况待核实"):
                    action = Action(piece, part.actor, part.verb, part.obj, None, PENDING)
                    break
        if not action:
            return unknown
        actions.append(action)
    directions, reasons = zip(*(direction(part, actions) for part in parts), strict=True)
    return Page(quote, ref[0] if ref else None, directions, reasons, tuple(actions))


def choose(claim, texts):
    parts = split(claim)
    if not parts:
        return routing.Plan(routing.HOLD, (), ())
    pages = tuple(check(parts, text) for text in texts)
    if any(None in page.directions for page in pages):
        reason = routing.UNCOVERED
    elif any(set(page.directions) == {"支持", "不足"} for page in pages):
        reason = routing.PART
    else:
        reason = routing.CLEAR
    return routing.Plan(reason, parts, pages)
