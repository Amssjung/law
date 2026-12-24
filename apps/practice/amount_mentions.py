"""文书和庭审共用的显式金额。格式有歧义时保留待核标记，不猜币种和数值。"""
import re
import unicodedata
from decimal import Decimal

CURRENCY = {
    "人民币": "CNY", "RMB": "CNY", "元": "CNY", "圆": "CNY",
    "美元": "USD", "美金": "USD", "US$": "USD", "欧元": "EUR", "€": "EUR",
    "港元": "HKD", "港币": "HKD", "HK$": "HKD", "日元": "JPY", "英镑": "GBP", "£": "GBP",
}
CODE = r"美元|美金|欧元|人民币|港元|港币|日元|英镑|USD|EUR|CNY|RMB|HKD|JPY|GBP|US\$|HK\$|[€£¥$]"
DIGIT = "零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖"
CN = DIGIT + "十百千万亿拾佰仟萬億点"
TRANSLATE = str.maketrans(DIGIT + "拾佰仟萬億", "001223456789123456789十百千万亿")
SCALE = {"十": 10, "百": 100, "千": 1000, "万": 10000, "亿": 100000000}
MENTION = re.compile(
    rf"(?<![A-Z0-9_.\-])(?<!\d,)(?P<sign>[-−负]?)(?:(?P<prefix>{CODE})[ \t]*(?P<symbol>[¥$]?)[ \t]*)?"
    rf"(?P<number>\d+(?:,\d+)*(?:\.\d+)?|[{CN}]+)"
    rf"[ \t]*(?P<scale>[十百千万亿]?)[ \t]*(?P<suffix>{CODE}|[元圆](?!素|件))?"
    rf"(?P<fraction>(?:[{DIGIT}\d]+角)?(?:[{DIGIT}\d]+分)?)(?:整|正)?",
)
ARABIC = re.compile(r"(?:\d{1,3}(?:,\d{3}){1,4}|\d{1,14})(?:\.\d{1,2})?")


def normalized(text):
    return unicodedata.normalize("NFKC", text).upper()


def _chinese_integer(raw):
    # 每一级只接受递减的单位。「一万二」「一百二」均不推断省略的位数。
    if raw == "0":
        return 0
    total = group = 0
    previous, section = 10000, 10**12
    digit = None
    zero = False
    for char in raw:
        if char == "0":
            if zero or digit is not None or not (total or group):
                raise ValueError
            zero = True
        elif char.isdigit():
            if digit is not None:
                raise ValueError
            digit = int(char)
        else:
            unit = SCALE[char]
            if unit >= 10000:
                if unit >= section or (digit is None and (not group or zero)):
                    raise ValueError
                if digit and previous not in (10000, 10) and not zero:
                    raise ValueError
                total += (group + (digit or 0)) * unit
                section, group, previous = unit, 0, 10000
            else:
                if unit >= previous or (digit is None and (unit != 10 or group or total)):
                    raise ValueError
                group += (digit or 1) * unit
                previous = unit
            digit, zero = None, False
    if zero and digit is None:
        raise ValueError
    if digit and not zero and (previous in (100, 1000) or (total and not group)):
        raise ValueError
    return total + group + (digit or 0)


def _value(match):
    raw = match["number"]
    scale = match["scale"]
    if raw[0].isdigit():
        if not ARABIC.fullmatch(raw):
            raise ValueError
        value = Decimal(raw.replace(",", ""))
    else:
        raw = raw.translate(TRANSLATE)
        if "点" in raw:
            if raw.endswith(("万", "亿")):
                raw, scale = raw[:-1], raw[-1]
            integer, digits = raw.split("点")
            if not re.fullmatch(r"\d{1,2}", digits):
                raise ValueError
            value = Decimal(f"{_chinese_integer(integer)}.{digits}")
        else:
            value = Decimal(_chinese_integer(raw))
    value *= SCALE.get(scale, 1)
    if match["fraction"]:
        parts = re.fullmatch(r"(?:(\d)角)?0?(\d)?(分)?", match["fraction"].translate(TRANSLATE))
        if (not parts or bool(parts[2]) != bool(parts[3]) or match["suffix"] not in ("元", "圆")
                or value != int(value)):
            raise ValueError
        value += Decimal(f"0.{parts[1] or 0}{parts[2] or 0}")
    return -value if match["sign"] else value


def mentions(text):
    """在已规范化文本中同时给出位置、数值、币种。调用方不能将位置当作原件偏移。"""
    for match in MENTION.finditer(text):
        labels = {c for c in (match["prefix"], match["symbol"], match["suffix"]) if c}
        if not labels and match["scale"] not in ("万", "亿") and not match["number"].endswith(("万", "亿", "萬", "億")):
            continue
        currencies = {CURRENCY.get(c, c) for c in labels if c not in ("¥", "$")}
        code = next(iter(currencies)) if len(currencies) == 1 else None
        if ("¥" in labels and code not in ("CNY", "JPY")) or ("$" in labels and code not in ("USD", "HKD")):
            code = None
        try:
            value = _value(match)
        except ValueError:
            value, code = None, None
        yield match.start(), match.end(), (value, code)


def separate_amounts(text):
    """单列金额，避免 USD100 等前缀写法被当作另一个订单编号。"""
    text = normalized(text)
    parts, found = [], []
    pos = 0
    for start, end, amount in mentions(text):
        parts.extend((text[pos:start], "金额"))
        found.append(amount)
        pos = end
    return "".join(parts) + text[pos:], found


def amounts(text):
    return [value for _, _, value in mentions(normalized(text))]
