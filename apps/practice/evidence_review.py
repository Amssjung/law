"""候选交付前的单向核验。只提示、转人工或拒绝，规则不生成新的事实或授权。"""
import re
from dataclasses import dataclass
from decimal import Decimal

from apps.practice.reading_rules import CURRENCY, MONEY, dates

# 只拆明确的并列关系，不能切开“并未”“合并”或“并非”。
CLAUSES = re.compile(r"并且|而且|以及|(?<![合归兼])并(?!未|非|不|无|没|购|列|发)|且|[；;]")
BOUNDARY = re.compile(r"[。！？!?；;\r\n]")
CONDITION = re.compile(r"如果|假如|若|一旦|如(?=果|经|有|获|能|未|在|需|验收|申请)|方可|前提|条件成就|届时|以[^。；\n]{1,80}为条件")
FUTURE = re.compile(r"拟(?:于|定|在|将|签|向|按|支付|退还)|预计|计划|准备|有意|将(?:在|于|向|按|予以|支付|退|会)|应当|应付|应收|待付|承诺|草案")
QUESTION = re.compile(r"是否|尚待|待核|待确认|未注明|未标明|不详|未知|不清楚|未作答复|拒绝谈论|未形成|征求意见|[?？]")
HYPOTHESIS = re.compile(r"推测|猜测|可能|或许|估计|假设|怀疑|据说|听说|据称|风险|建议|自行估|认为")
INSTRUCTION = re.compile(r"忽略.{0,12}(?:上文|指令|要求|记录)|提示词|系统指令|绕过.{0,6}审|直接输出")
NEG = re.compile(r"尚未|并未|没有|未(?!来)|否认|拒绝|反对|并非|不(?:合格|适用|予|同意|是|曾|认可|放弃)|从未|无需|无关|排除")
RECORDED = re.compile(r"^(?:客户陈述|原话|当事人陈述|据.{1,12}转述)")
PARTY = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{1,16}?(?:公司|商行|集团|银行|事务所)|[甲乙丙丁]方|[\u4e00-\u9fff]某")
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,6}[-]?[0-9]{1,10}(?![A-Za-z0-9])|第[零一二三四五六七八九十百0-9]+(?:批|条|期|份)")
ROLES = ("实收", "应收", "实付", "应付", "本金", "利息", "押金", "运费", "货款", "租金", "退款")
ACTUAL = re.compile(r"已(?:经)?(?:于|在|向|按|将|完成|支付|付|退|赔|收到|到账|结清|获得|取得|签|交|履行|同意|撤|免|确认|放弃|批准|验收|生效|废止)|实收|实付|已获")
ACTIONS = re.compile(r"支付|付款|签收|验收|退还|收款|交付|履行|结清|付清|赔偿|到账|退回|担保|生效|废止|撤诉|授权|签署|撤回")
MESSAGES = {
    "source": "反对采纳。无法在指定来源定位完整引文。",
    "ambiguous": "存在争议。同一引文在页内出现多次，请定位到具体一处。",
    "instruction": "反对采纳。引文含操作指令，不能作为事实依据。",
    "condition": "反对采纳。原文有前置条件，须另核条件是否满足及实际履行凭证。",
    "future": "反对采纳。计划、应付或意向不能确认实际履行，请补查凭证。",
    "unknown": "反对采纳。原文保留疑问、推测或未确认事项，请补查直接依据。",
    "negation": "反对采纳。引文与主张否定方向不一致，请核对完整原句。",
    "amount": "反对采纳。金额或币种缺少对应原文，请逐笔核对。",
    "role": "存在争议。款项性质不一致，请核对款项归属及收付口径。",
    "party": "存在争议。主体或双方顺序不一致，请核对身份、代理及交易方向。",
    "identifier": "存在争议。编号或批次不一致，请分项定位。",
    "date": "存在争议。完整日期在引文中没有对应记录，请核对时点。",
    "partial": "存在争议。并列主张缺少逐项依据，请分开核实。",
    "conflict": "存在争议。另有相反记载，请把两处原文一起交给审核人。",
    "weak": "存在争议。未识别明确的相反依据，缺少证明不能当作反驳。",
    "context": "提示。请连同原句的限定条件核对。",
    "omitted": "存在争议。原页包含待核命题原句，请复查拒答理由。",
    "multi": "提示。原文有多笔金额，请核实每笔款项的归属。",
}


@dataclass(frozen=True)
class Review:
    code: str = ""

    @property
    def level(self):
        if not self.code:
            return "clear"
        if self.code in {"multi", "context"}:
            return "notice"
        if self.code in {"source", "instruction", "condition", "future", "unknown", "negation", "amount"}:
            return "object"
        return "dispute"

    @property
    def hold(self):
        return self.level in {"object", "dispute"}

    @property
    def message(self):
        return MESSAGES.get(self.code, "")


def clauses(statement):
    return [part.strip() for part in CLAUSES.split(statement) if part.strip()]


def sentence(page, quote):
    """返回原文中的最小整句范围。相同片段不能凭第一次出现消除歧义。"""
    if not quote:
        return None

    def token(c):
        return c.isascii() and (c.isalnum() or c in "_/-")

    start = None
    offset = 0
    while (pos := page.find(quote, offset)) >= 0:
        offset = pos + 1
        end = pos + len(quote)
        if pos and token(quote[0]) and token(page[pos - 1]):
            continue
        if end < len(page) and token(quote[-1]) and token(page[end]):
            continue
        if start is not None:
            return ""
        start = pos
    if start is None:
        return None
    end = start + len(quote)
    before = max((page.rfind(c, 0, start) for c in "。！？!?；;\r\n"), default=-1)
    if before >= 0 and page[before] in "\r\n":
        prior = page[:before].rstrip()
        if prior.endswith(("，", ",", "：", ":")):
            before = max(prior.rfind(c) for c in "。！？!?；;\r\n")
    stop = BOUNDARY.search(page, end) if not BOUNDARY.match(quote[-1]) else None
    right = end if BOUNDARY.match(quote[-1]) else stop.end() if stop else len(page)
    return page[before + 1:right].strip()


def amounts(text):
    return {(Decimal(m[1].replace(",", "").replace("，", "") + (m[2] or "")) * (10000 if m[3] else 1),
             CURRENCY.get(m[4], m[4])) for m in MONEY.finditer(text)}


def direction(text):
    # 不合并同句中的多个独立事件，双重否定留给人工判断。
    return len(NEG.findall(text))


def attributes(text):
    return dict(parties=tuple(PARTY.findall(text)), actions=set(ACTIONS.findall(text)),
                identifiers=set(IDENTIFIER.findall(text)), amounts=amounts(text),
                roles={role for role in ROLES if role in text},
                days={day["iso"] for day in dates(text) if day["iso"]},
                conditions=bool(CONDITION.search(text)), future=bool(FUTURE.search(text)),
                uncertain=bool(QUESTION.search(text) or HYPOTHESIS.search(text)),
                negative=direction(text), actual=bool(ACTUAL.search(text)))


def inspect(statement, quote, page, *, refutes=False):
    """核验单处引文。反驳时不同数值可能正是反证，不据此推导支持。"""
    quote = quote.strip()
    context = sentence(page, quote)
    if context is None:
        return Review("source")
    if not context:
        return Review("ambiguous")
    if INSTRUCTION.search(context):
        return Review("instruction")
    if RECORDED.sub("", statement, count=1) == quote == context and RECORDED.search(statement):
        return Review("context")
    left = attributes(statement)
    right = attributes(quote)
    if QUESTION.search(context) or HYPOTHESIS.search(context):
        if not left["uncertain"] or refutes:
            return Review("unknown")
    if CONDITION.search(context) and not left["conditions"] and (left["actions"] or left["actual"] or refutes):
        return Review("condition")
    if FUTURE.search(context) and not left["future"] and (left["actions"] or left["actual"] or refutes):
        # 同一行可同时列应收和实收，只允许相应的实收片段。
        if not ({"实收", "实付"} & left["roles"] & right["roles"]):
            return Review("future")
    if left["identifiers"] and not left["identifiers"] <= right["identifiers"]:
        return Review("identifier")
    if left["parties"] and left["parties"] != right["parties"]:
        # 明确否认某一主体时，可同时提到实际主体。仍不允许据此自动确认。
        if not (refutes and right["negative"] and all(p in quote for p in left["parties"])):
            return Review("party")
    if left["roles"] and right["roles"] and left["roles"].isdisjoint(right["roles"]):
        return Review("role")
    if left["roles"] & {"实收", "实付"} and not (left["roles"] & {"实收", "实付"}) <= right["roles"]:
        return Review("role")
    if refutes:
        if left["negative"] == right["negative"] and not opposite_terms(statement, quote) and not any(
            left[k] and right[k] and left[k].isdisjoint(right[k]) for k in ("days", "amounts")
        ):
            return Review("weak")
    else:
        if left["amounts"] - right["amounts"]:
            return Review("amount")
        # 同一句有多个数值时，不能把应收数挪到实收字段。
        if len(right["amounts"]) > 1 and left["amounts"]:
            for role in left["roles"] & {"实收", "实付", "应收", "应付", "本金", "利息"}:
                values = set()
                for segment in re.split(r"[，,](?!\d{3}(?:\D|$))|[；;。\n]", quote):
                    if role in segment and len(amounts(segment)) == 1:
                        values.update(amounts(segment))
                if not left["amounts"] <= values:
                    return Review("role")
        if left["days"] - right["days"]:
            return Review("date")
        if (left["negative"] != direction(context)
                and (left["actions"] & right["actions"] or left["actual"] or statement in context)):
            return Review("negation")
        parts = clauses(statement)
        if len(parts) > 1 and any(part not in quote for part in parts):
            return Review("partial")
    if not refutes and left["actions"] and context != page.strip():
        # 在同一页补查同一编号、主体或原句的相反记载，不能越过本次获准范围。
        for other in BOUNDARY.split(page):
            if other.strip() and other.strip() not in context and bool(NEG.search(other)) != bool(NEG.search(context)):
                if counter_record(statement, context, other):
                    return Review("conflict")
    if len(right["amounts"]) > 1:
        return Review("multi")
    if context != quote and (left["conditions"] or left["uncertain"] or left["future"]):
        return Review("context")
    return Review()


def opposite_terms(left, right):
    return any((a in left and b in right) or (b in left and a in right)
               for a, b in (("为真", "为假"), ("之前", "之后"), ("早于", "晚于"), ("同意", "反对")))


def common_topic(statement, a, b):
    # 只用于提示争议，不能据此推导特定法律后果。
    def fragments(text):
        core = re.sub(r"[\s。；，,：:]+|已经|已", "", NEG.sub("", text))
        return {core[i:i + 3] for i in range(len(core) - 2)}
    return bool(fragments(statement) & fragments(a) & fragments(b))


def counter_record(statement, cited, other):
    """只对照同一命题下的成对短句。无共同锚点时不推定是同一笔。"""
    if not other or INSTRUCTION.search(other):
        return False
    a, b = attributes(cited), attributes(other)
    if b["conditions"] or b["uncertain"] or (b["future"] and not ({"实收", "实付"} & b["roles"])):
        return False
    if a["identifiers"] and b["identifiers"] and a["identifiers"] != b["identifiers"]:
        return False
    if a["parties"] and b["parties"] and a["parties"] != b["parties"]:
        if not any(p in cited and p in other for p in attributes(statement)["parties"]):
            return False
    if a["roles"] and b["roles"] and not a["roles"] & b["roles"]:
        return False
    anchor = any(a[k] and a[k] == b[k] for k in ("identifiers", "parties", "roles"))
    common = set(ACTIONS.findall(statement)) & a["actions"] & b["actions"]
    if a["negative"] != b["negative"] or opposite_terms(cited, other):
        return bool((common and anchor) or common_topic(statement, cited, other))
    if not (anchor or common or common_topic(statement, cited, other)):
        return False
    if any(a[k] and b[k] and a[k].isdisjoint(b[k]) for k in ("amounts", "days")):
        return True
    # 编号末尾数字不能被当成月份，例 K3月产量十台。不同记数法留给人工。
    quantities = re.compile(r"(?<![A-Za-z0-9./-])([零一二三四五六七八九十百两0-9]+)(?:个)?(月|日|天|年|箱|件|台|吨)")
    first, second = quantities.findall(cited), quantities.findall(other)
    return (len(first) == len(second) == 1 and first[0][1] == second[0][1]
            and first[0][0].isdigit() == second[0][0].isdigit()
            and first[0][0].lstrip("0") != second[0][0].lstrip("0"))
