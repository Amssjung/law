"""两个明确动作的离线核对。命题拆分、单段比对都不接收模型输出或预标。"""
import re
from dataclasses import dataclass

from scripts.r14a import claims
from scripts.r14b import events
from scripts.r14c import review

ACTOR = rf"(?:{events.PARTY}|[甲乙丙丁]方)"
MARK = rf"(?:{events.MARK}|明确没有)"
VERB = rf"(?:{claims.ACTION.pattern}|领取)"
OBJECT = r"[\u4e00-\u9fff]{1,14}"
ACTIVE = re.compile(rf"(?P<actor>{ACTOR})?(?P<mark>{MARK})?(?P<verb>{VERB})(?P<le>了)?(?P<obj>{OBJECT})")
PASSIVE = re.compile(rf"(?P<obj>{OBJECT}?)(?:亦|也)?(?P<mark>{MARK})由(?P<actor>{ACTOR})(?P<verb>{VERB})")
JOIN = re.compile(r"并且|且|(?<![合兼归])并(?!未|不|非|无|没|购|列|发)")
REF = re.compile(r"^【(订单|交接单|批次)([A-Z]{1,6}-\d{2,10})】")
LIMIT = re.compile(r"未必|并非|否认|并不|尚无|不能|不曾|没有证据|未见|未找到|未能|如果|一旦|假如|若|"
                   r"条件|之后|之前|以后|届时|才|拟|计划|打算|要求|应该|应当|据称|据说|声称|转述|可能|"
                   r"或|分别|部分|之一|除外|仅|均|同时|依次|随后|此前|在此|先后|不再|不曾|无需|"
                   r"[。；;：:！？?!、\r\n]|[0-9年月日]")
RESIDUAL = re.compile(rf"{MARK}|{VERB}|了|无|不|非|没|否|转交|指示|似乎|推测|考虑|待|准备|能否|"
                      r"将|前|后|但|仍|是否|受托|同意|承诺|有权|并|再|却|因|完成|打算|拒绝|"
                      r"从|向|由|通过|代为|正在|受理|授权|为此|可能|曾|时|需|须|应(?!商)|如|仍|继续|转告|声称|称|告知|转达|同样|否定|说|责令|不再|本应|"
                      r"以及|而且|还要|其中|虽然|认为|表示|撤销|办妥|失败|过期|中止|取消|作废|属实")


@dataclass(frozen=True)
class Fact:
    actor: str
    verb: str
    obj: str
    done: bool

    @property
    def text(self):
        return self.actor + ("已" if self.done else "未") + self.verb + self.obj


@dataclass(frozen=True)
class Page:
    quote: str
    reference: str | None
    directions: tuple[str | None, str | None]
    reasons: tuple[str, str]


def safe(text):
    return (isinstance(text, str) and 0 < len(text) <= 100 and not LIMIT.search(text)
            and not review.rules.INSTRUCTION.search(text) and not review.rules.CONDITION.search(text)
            and not review.rules.HYPOTHESIS.search(text))


def parse(text, previous=None, inherit_done=False, evidence=False):
    match = ACTIVE.fullmatch(text)
    if evidence and not match:
        match = PASSIVE.fullmatch(text)
    if not match:
        return None
    mark = match["mark"]
    actor = match["actor"] or (previous.actor if previous else None)
    le = match.groupdict().get("le")
    if (not actor or RESIDUAL.search(actor) or RESIDUAL.search(match["obj"]) or re.search(ACTOR, actor[:-1])
            or actor.startswith(("该", "其", "本"))
            or (previous and previous.actor != actor) or (le and mark and not mark.startswith("已"))):
        return None
    if not mark and not le:
        # 只允许肯定动作直接并列。否定词绝不自动继承到下一项。
        if not (inherit_done and previous and previous.done and not match["actor"]):
            return None
    return Fact(actor, match["verb"], match["obj"], not mark or mark.startswith("已"))


def split(claim):
    if not safe(claim) or not re.fullmatch(r"[\u4e00-\u9fff]+", claim):
        return None
    pieces = JOIN.split(claim)
    if len(pieces) != 2:
        return None
    a = parse(pieces[0])
    b = parse(pieces[1], a, inherit_done=True) if a else None
    if not a or not b or (a.verb, a.obj) == (b.verb, b.obj):
        return None
    return a, b


def check(parts, quote):
    """只在单段内恢复明确省略的主体。原句无法完整解析时不给缺失子项判方向。"""
    unknown = Page(quote, None, (None, None), ("原文范围待核",) * 2)
    if not isinstance(quote, str) or len(quote) > 100:
        return unknown
    text = quote.strip().removesuffix("。")
    ref = REF.match(text)
    if ref:
        text = text[ref.end():]
    if not safe(text) or "【" in text or "】" in text:
        return unknown
    pieces = re.split("[，,]", text) if re.search("[，,]", text) else JOIN.split(text)
    if len(pieces) > 2 or not all(pieces):
        return unknown
    first = parse(pieces[0], evidence=True)
    if not first or first.actor != parts[0].actor:
        return unknown
    records = [first]
    pending = False
    if len(pieces) == 2:
        second = re.sub(r"^(?:也|亦|但|却|另|并(?!未|非|不))", "", pieces[1])
        record = parse(second, first, inherit_done=not re.search("[，,]", text), evidence=True)
        if record is not None:
            records.append(record)
        elif not any(second in ("准备" + p.verb + p.obj, p.obj + p.verb + "情况待核实")
                     and p.actor == first.actor and (p.verb, p.obj) != (first.verb, first.obj) for p in parts):
            return unknown
        else:
            pending = True
    directions, reasons = [], []
    for target in parts:
        hits = [r for r in records if (r.verb, r.obj) == (target.verb, target.obj)]
        if len(hits) > 1:
            return unknown
        if hits:
            directions.append("支持" if hits[0].done == target.done else "反驳")
            reasons.append("同一主体、动作和对象，核对完成与否定方向")
        elif any(r.verb == target.verb and (r.obj in target.obj or target.obj in r.obj) for r in records):
            directions.append(None)
            reasons.append("对象范围存在包含关系")
        else:
            directions.append("不足")
            reasons.append("该项只有准备或待核表述" if pending else "本段只记载其他动作或对象")
    return Page(quote, ref[0] if ref else None, tuple(directions), tuple(reasons))


def whole(pair):
    """仅合并单段内的两个方向，不将来自 A、B 的两份部分支持拼成整句。"""
    if "反驳" in pair:
        return "反驳"
    if None in pair:
        return None
    return "支持" if pair == ("支持", "支持") else "不足"
