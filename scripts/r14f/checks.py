"""独立核对单一事项。入口只有命题和一段原文，不读取模型答案或案件历史。"""
import re
from dataclasses import dataclass
from decimal import Decimal

from apps.practice.amount_mentions import mentions, normalized
from scripts.r14b import events
from scripts.r14c import review

PARTY = rf"(?:{events.PARTY}|[甲乙丙丁]方)"
MARK = events.MARK
PAY = re.compile(rf"({PARTY})({MARK}|拟|应当|应)?向({PARTY})({MARK}|拟|应当|应)?支付(了)?"
                 r"(货款|利息|本金|押金|运费|服务费|尾款|租金|违约金)(.{1,48})")
GRANT = re.compile(rf"({PARTY})({MARK})(?:书面)?授权({PARTY})(代签|签订|领取|代收|代办|签收)([\u4e00-\u9fff]{{1,18}})")
REVOKE = re.compile(rf"({PARTY})({MARK})(撤回|撤销)([\u4e00-\u9fff]{{1,18}}?)的?授权")
COMPLEX = re.compile(r"[，；;。\r\n！？?]|(?<![0-9]),|,(?![0-9])|并非|未必|并不|不一定|可能|部分|仅|除外|"
                     r"或|同时|但|否认|转述|无法排除|不能排除|并无|尚有|据称|表示|曾经|据说|声称|代为")
UNSAFE = re.compile(rf"{MARK}|未|不|没|否|再|暂停|取消|撤回|撤销|授权|终止|申请|拟|应|须|需|计划|准备|待|"
                    r"同意|承诺|已经|可|无|若|将|由|从|向|之前|之后|支付|签署|除了|指示|通知|要求|请|没有|不是|非")
DOCUMENT = re.compile(rf"(许可|通知|决定|批件|合同|协议|函件)\s*([A-Z]{{1,6}}-\d{{1,10}})\s*({MARK})(生效|签发|公布|送达|寄出|发出|签署|签收)")
NUMBERED = re.compile(r"([一二三四五六七八九十]{1,3})号([\u4e00-\u9fff]{1,12})")
UNKNOWN = (None, "范围未覆盖")


@dataclass(frozen=True)
class Payment:
    payer: str
    recipient: str
    purpose: str
    amount: Decimal
    currency: str
    done: bool | None


def payment(text):
    match = PAY.fullmatch(text)
    if not match:
        return None
    payer, before, recipient, after, le, purpose, raw = match.groups()
    if (payer == recipient or UNSAFE.search(payer) or UNSAFE.search(recipient)
            or (before and after) or (le and (before or after))):
        return None
    token = normalized(raw.strip())
    values = list(mentions(token))
    if len(values) != 1 or values[0][:2] != (0, len(token)):
        return None
    amount, currency = values[0][2]
    if amount is None or amount <= 0 or not currency:
        return None
    mark = before or after or le
    if not mark:
        return None
    done = None if mark in ("拟", "应", "应当") else mark.startswith("已") or mark == "了"
    return Payment(payer, recipient, purpose, amount, currency, done)


def authority(text):
    match = GRANT.fullmatch(text) or REVOKE.fullmatch(text)
    if not match:
        return None
    actor, mark, *scope = match.groups()
    fields = scope[1:] if match.re is REVOKE else scope
    if UNSAFE.search(actor) or any(UNSAFE.search(s) for s in fields):
        return None
    return actor, tuple(scope), mark.startswith("已")


def same_state(left, right):
    return ("支持" if left == right else "反驳"), "逐字检查同一事项的完成状态与否定方向"


def compare(claim, quote):
    if any(not isinstance(s, str) or not 0 < len(s) <= 100 for s in (claim, quote)):
        return UNKNOWN
    left, right = (s.strip().removesuffix("。") for s in (claim, quote))
    if any(not s or COMPLEX.search(s) or review.rules.CLAUSES.search(s) or review.rules.INSTRUCTION.search(s)
           or review.rules.CONDITION.search(s) for s in (left, right)):
        return UNKNOWN
    if "支付" in left or "支付" in right:
        a, b = payment(left), payment(right)
        if not a or not b or a.done is None:
            return UNKNOWN
        if (a.payer, a.recipient) == (b.recipient, b.payer):
            return "不足", "核对谁付给谁，反向交易可以同时存在"
        if (a.payer, a.recipient) != (b.payer, b.recipient):
            return UNKNOWN
        if a.purpose != b.purpose:
            return "不足", "按用途区分不同款项"
        if a.currency != b.currency:
            return "不足", "数字相同时也要逐字核对币种，不推定兑换"
        if a.amount != b.amount:
            return "不足", "核对金额，不能假定两笔互相排斥"
        if b.done is None:
            return "不足", "区分应付、拟付和实际履行"
        return same_state(a.done, b.done)
    if "授权" in left or "授权" in right:
        a, b = authority(left), authority(right)
        if not a or not b or a[0] != b[0]:
            return UNKNOWN
        if a[1] != b[1]:
            # 不将撤回授权与从未授权混为一谈，也不推定宽窄权限互相包含。
            if len(a[1]) != len(b[1]) or (len(a[1]) == 2 and a[1][0] != b[1][0]):
                return UNKNOWN
            if len(a[1]) == 3 and a[1][:2] != b[1][:2]:
                if a[1][0] != b[1][0] or {a[1][1], b[1][1]} == {"签订", "代签"}:
                    return UNKNOWN
                return "不足", "逐项核对授权对象及获准动作"
            if a[1][-1] in b[1][-1] or b[1][-1] in a[1][-1]:
                return UNKNOWN
            return "不足", "核对授权涉及的具体事项，其他权限可以同时存在"
        return same_state(a[2], b[2])
    a, b = DOCUMENT.fullmatch(left), DOCUMENT.fullmatch(right)
    if a and b and a[1] == b[1]:
        if a[2] != b[2]:
            return "不足", "逐位核对文件编号"
        if a[4] == b[4]:
            return same_state(a[3].startswith("已"), b[3].startswith("已"))
        if b[4] in events.PRECEDES.get(a[4], ()):
            return "不足", "核对文件的前置步骤与实际完成状态"
        return UNKNOWN
    target, _ = events.extract(review.normalize(left))
    if not target or review.LIMIT.search(left):
        return UNKNOWN
    record, _ = events.extract(review.normalize(right))
    if record and (target.actor, target.action) == (record.actor, record.action):
        x, y = NUMBERED.fullmatch(target.obj), NUMBERED.fullmatch(record.obj)
        if x and y and x[2] == y[2] and x[1] != y[1] and not review.LIMIT.search(right):
            return "不足", "核对完整物品编号，不能按末位匹配"
    direction, why = review.compare(target, right)
    if direction is None:
        return UNKNOWN
    if why == "同一事项核对完成状态":
        return direction, "逐字检查同一事项的完成状态与否定方向"
    return direction, "单独核对" + why
