"""只对照本次指示与本稿中明示的款项，不跨案推断主体、授权或交易。"""
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from apps.practice.amount_mentions import mentions, normalized

# 保留原称谓，不把「对方」自动归到甲、乙任一方。
PARTY = r"(?:[甲乙丙丁戊己庚辛壬癸]方|我方|对方|买方|卖方|出借人|借款人|债权人|债务人|[\w·]{1,48}?(?:公司|企业|银行|商行|事务所|厂))"
PAY = r"支付给|支付|付款给|付款|给付|转账给|转账|汇款给|汇款|偿还|归还|退还|返还|退回|退款|付给|付"
ACTION = re.compile(PAY)
RECEIVE = re.compile(r"收到|收取|收款")
SUBJECT = re.compile(rf"({PARTY})(?:应当|应|须|将|已|无需|不得|尚未|未|已经|负责|同意|可)*$")
TARGET = re.compile(rf"(?:向|给|至)({PARTY})")
AFTER = re.compile(rf"^(?:给|至|支付给|转给)({PARTY})")
KIND = re.compile(r"违约金|本息|手续费|服务费|律师费|费用|本金|利息|罚息|货款|尾款|定金|订金|保证金|赔偿金|租金|和解款|退款")
LIMITS = {
    "上限": r"不超过|不得超过|不高于|至多|最多|上限|以内|以下",
    "下限": r"不少于|不得少于|不低于|至少|最低|下限|以上",
    "小于": r"低于|少于|小于|不足",
    "大于": r"高于|超过|多于|大于",
}
CONDITION = re.compile(r"(?:如若|如果|若|仅在|待|收到|取得|经|完成|验收|交付|开票|签署).{0,48}?(?:后|前|时|方可|才)")
DEADLINE = re.compile(r"于?(?:\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?|[一二两三四五六七八九十百\d]+个?(?:工作日|日|天|个月))(?:之?[内前后])?")
NAMED_TARGET = re.compile(rf"向([\w·]{{1,32}}?)(?={PAY})")
NEGATIVE = re.compile(r"无需|无须|不必|不得(?!超过|少于)|禁止|拒绝|不予|不应|不支付|不付款")
SEPARATOR = re.compile(r"[,，。；;、！？\n]|以及|另行支付|另付")
PREFIX = re.compile(r"^(?:客户|书面|指示|确认|同意|要求|仅限|授权|由|请|约定|双方约定|本案|:)+")
BOUND_SUFFIX = re.compile(r"^(?:以内|以下|以上)")


@dataclass(frozen=True)
class Payment:
    amount: tuple[Decimal | None, str | None]
    payer: str
    recipient: str
    purpose: str
    limit: str
    condition: tuple[str, tuple[str, ...]]
    state: str


def _parties(before, after):
    received = RECEIVE.search(before)
    receiver = SUBJECT.search(before[:received.start()]) if received else None
    if receiver:
        before = before[received.end():].removeprefix("了")
    before = DEADLINE.sub("", before)
    action = ACTION.search(before)
    target = TARGET.search(before) or NAMED_TARGET.search(before)
    trailing = AFTER.match(after)
    destination = target or trailing or receiver
    recipient = destination[1] if destination else ""
    start = min((m.start() for m in (target, action) if m), default=len(before))
    subject = SUBJECT.search(before[:start])
    payer = subject[1] if subject else ""
    if action and action[0].endswith("给") and not recipient:
        recipient = before[action.end():]
    if not payer and action:
        name = before[:start]
        if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name) and not re.search(
                r"分|期|已|未|后|前|需|不得|上限|下限|最多|至少|利息|本金|违约金", name):
            payer = name
    return payer, recipient


def payments(text):
    text = normalized(text)
    rows = list(mentions(text))
    previous = 0
    for i, (start, end, amount) in enumerate(rows):
        following = rows[i + 1][0] if i + 1 < len(rows) else len(text)
        left = re.sub(r"[ \t]", "", text[previous:start])
        right = re.sub(r"[ \t]", "", text[end:following])
        previous = end
        before = PREFIX.sub("", SEPARATOR.split(left)[-1])
        after = SEPARATOR.split(right)[0]
        payer, recipient = _parties(before, after)
        kinds = KIND.findall(before)
        purpose = kinds[-1] if kinds else ""
        if not purpose and re.search("退款|退还|返还|退回", before):
            purpose = "退款"
        if not purpose:
            suffix = KIND.match(after.removeprefix("作为").removeprefix("用于"))
            if suffix:
                purpose = suffix[0]
        suffix = BOUND_SUFFIX.match(after)
        bounds = before + (suffix[0] if suffix else "")
        limit = next((name for name, pattern in LIMITS.items() if re.search(pattern, bounds)), "")
        clause = re.split(r"[。；;\n]", left)[-1]
        condition = CONDITION.search(clause)
        timing = (condition[0] if condition else "", tuple(DEADLINE.findall(clause)))
        state = ""
        if NEGATIVE.search(before):
            state = "禁止或免付"
        elif re.search(r"尚未|未付|未支付|未收", before):
            state = "未履行"
        elif re.search(r"已付|已支付|已收", before):
            state = "已履行"
        if RECEIVE.search(before) and not ACTION.search(before) and not condition:
            state += "收款"
        yield Payment(amount, payer, recipient, purpose, limit, timing, state)


def compare(instruction, text):
    expected, proposed = list(payments(instruction)), list(payments(text))
    if any(row.amount[1] is None for row in expected + proposed):
        return "金额写法或币种不明确，请核对原文中的数值、符号和单位。"
    if not expected:
        return None
    if Counter(row.amount for row in expected) != Counter(row.amount for row in proposed):
        return "客户指示载明的金额、币种或笔数与正文不符，请重新核对。"
    if Counter(expected) != Counter(proposed):
        return "请逐笔核对付款人、收款人、款项用途、金额上下限及履行条件，正文与客户指示不能一一对应。"
    return None


def outside_scope(scope, text, counterparty):
    """签约凭证另行审核。仅校验明确的收款对象和单笔金额范围，多笔不自行相加。"""
    proposed = list(payments(text))
    restricted = list(payments(scope))
    scope = normalized(scope)
    counterparties = re.findall(r"(?:仅限|只能|仅可)?与([\w·]{1,48}?)签(?:订|署|约|字)", scope)
    if any(name != normalized(counterparty).strip() for name in counterparties):
        return True
    targets = {m[1] for pattern in (TARGET, NAMED_TARGET) for m in pattern.finditer(scope)}
    if targets and (not proposed or any(row.recipient not in targets for row in proposed)):
        return True
    if not restricted:
        return bool(re.search(r"上限|下限|限额|超过|少于|至多|至少|[¥$€£]", scope))
    if len(restricted) != 1 or len(proposed) != 1:
        return True
    rule, row = restricted[0], proposed[0]
    target, currency = rule.amount
    actual, code = row.amount
    if not currency or currency != code or any(rule.condition) or rule.state:
        return True
    if ((rule.payer and rule.payer != row.payer) or (rule.recipient and rule.recipient != row.recipient)
            or (rule.purpose and rule.purpose != row.purpose)):
        return True
    if (row.limit and row.limit != rule.limit) or (actual < 0 <= target) or (target < 0 <= actual):
        return True
    return {"上限": actual > target, "下限": actual < target, "小于": actual >= target,
            "大于": actual <= target, "": actual != target}[rule.limit]
