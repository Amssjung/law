"""从完整原句提取本案两方之间的明确付款表述，不查询或保存案件。"""
import re

from apps.practice.amount_mentions import mentions, normalized

STATES = {"已": "已付", "已经": "已付", "尚未": "未付", "未": "未付", "应": "应付", "应当": "应付",
          "拟": "拟付", "": "状态待核"}


def payment_parser(parties):
    """调用方为本案提供两方全名到角色的映射。"""
    if len(parties) != 2 or "" in parties:
        raise ValueError("需要两个不同的本案主体")
    name = "(?:" + "|".join(map(re.escape, parties)) + ")"
    state = "(已经|尚未|应当|已|未|应|拟)?"
    pattern = re.compile(rf"({name})\s*{state}\s*向\s*({name})\s*{state}\s*"
                         r"(?:支付|给付|偿还|汇款|转账)\s*(本金|利息|违约金|尾款|货款|租金|服务费)?\s*(.{1,64})")

    def parse(quote):
        match = pattern.fullmatch(quote.rstrip("。；;").rstrip())
        if not match or match[1] == match[3] or (match[2] and match[4]):
            return None
        token = normalized(match[6].strip())
        values = list(mentions(token))
        if len(values) != 1 or values[0][:2] != (0, len(token)):
            return None
        value, currency = values[0][2]
        if not currency or value is None or value <= 0:
            return None
        return dict(payer=parties[match[1]], recipient=parties[match[3]],
                    state=STATES[match[2] or match[4] or ""], purpose=match[5] or "",
                    amount=format(value, "f"), currency=currency)

    return parse
