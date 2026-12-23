"""首轮阅卷只整理原文线索。相同文字、编号和日期都不能证明身份或交易相同。"""
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from apps.practice.ranking import TEMPLATE

# 保留标点及页内偏移。过长的连续文本分段扫描并明确提示人工核对断点。
SENTENCE = re.compile(r"[^。！？；\n\r!?;]+[。！？；!?;]?")
DATE = re.compile(
    r"(?<!\d)(?:(\d{4})[-./年])?(\d{1,2}|[一二三四五六七八九十]{1,2})月"
    r"(\d{1,2}|[一二三四五六七八九十]{1,3})[日号]|(?<!\d)(\d{4})[-./](\d{1,2})[-./](\d{1,2})(?!\d)"
)
ROLE = re.compile(r"(签约方|合同主体|签署方|付款方|收款方|开票方|收款人|委托人|受托人|甲方|乙方|丙方)"
                  r"\s*(?:[：:]|为)\s*([^，,、：:。；;\s！？]{1,64})")
VERB_ROLE = re.compile(r"(?:合同由|由|^|[，,、])([\u4e00-\u9fffA-Za-z0-9（）()]{1,36}?(?:公司|集团|银行|商行|事务所)|[甲乙丙丁])(?:负责)?(签订|签署|收款|开票)(?=[，,、。；;！]|$)")
VERB_NAMES = {"签订": "签约方", "签署": "签署方", "收款": "收款方", "开票": "开票方"}
REFERENCE = re.compile(r"(合同|订单|项目|交易|批次)(?:编号|号)\s*[：:]?\s*([a-zA-Z0-9][a-zA-Z0-9_-]{1,63})")
SUBJECT = re.compile(r"^([\u4e00-\u9fffA-Za-z0-9]{2,36}?)(?=项目|仓库|送达|结算单|入库|收货|尾款|验收|货款)")
PAYMENT = re.compile(r"未(?:能|全部|全额|实际)?(?:付清|支付|付款|结清|到账|入账|收款|收到)|"
                     r"没有(?:到账|入账|收到|支付)|拒付|不曾付清|已(?:经)?付清|已(?:经)?(?:付款|支付|结清|到账|入账|收款|收到)")
UNCERTAIN = re.compile(r"是否|待核|不明|无法|不能确定|尚不能|可能|否认|并非|不排除|若|假如|[?？]")
QUANTITY = re.compile(r"([0-9]{1,12}|[零一二三四五六七八九十百千万两]{1,16})(件|箱|台|吨|套)")
MONEY = re.compile(r"(?<![\d.\-])(?<!\d[,，])(\d{1,3}(?:[,，]\d{3}){1,4}|\d{1,14})(\.\d{1,2})?\s*(万)?(美元|欧元|人民币|元|USD|CNY|EUR)")
CURRENCY = {"美元": "USD", "欧元": "EUR", "人民币": "CNY", "元": "CNY"}
QUESTIONS = {
    "付款表述": "核对是否为同一笔款项、同一时点，并调取流水及收款凭证。",
    "送达日期": "核对送达对象、方式、批次和签收回执。",
    "收货数量": "核对批次、计量单位、送货单及复点记录。",
    "主体名称": "核对登记信息、签约和收付款权限。是否存在委托收款、代付或代开发票安排？",
    "金额": "核对交易编号、币种、计价口径及款项归属，不自动抵扣。",
}
MAX_EXCERPTS = 2000


def day_number(value):
    if value.isdecimal():
        return int(value)
    digits = "零一二三四五六七八九"
    if "十" not in value:
        return digits.index(value) if len(value) == 1 else 0
    a, _, b = value.partition("十")
    if len(a) > 1 or len(b) > 1 or b == "十":
        return 0
    return (digits.index(a) if a else 1) * 10 + (digits.index(b) if b else 0)


def dates(text):
    for match in DATE.finditer(text):
        year, month, day = match.groups()[:3] if match[2] else match.groups()[3:]
        try:
            parsed = date(int(year or 2000), day_number(month), day_number(day))
        except ValueError:
            yield {"raw": match[0], "iso": None, "label": "日期无效，待核"}
        else:
            yield {"raw": match[0], "iso": parsed.isoformat() if year else None,
                   "label": parsed.isoformat() if year else f"{parsed:%m-%d}（年份不明）"}


def extract(text, parties):
    roles = [{"role": m[1], "name": m[2]} for m in ROLE.finditer(text)]
    roles.extend({"role": VERB_NAMES[m[2]], "name": m[1]} for m in VERB_ROLE.finditer(text)
                 if not UNCERTAIN.search(m[1]))
    mentions = [name for name in parties if name in text]
    refs = [f"{m[1]}号：{m[2]}" for m in REFERENCE.finditer(text)]
    when = list(dates(text))
    values = []
    uncertain = bool(UNCERTAIN.search(text))
    for m in PAYMENT.finditer(text):
        negative = m[0].startswith(("未", "没有", "拒", "不曾"))
        values.append(("付款表述", "否定措辞" if negative else "肯定措辞"))
    if re.search(r"送达|签收|妥投", text):
        values.extend(("送达日期", d["label"]) for d in when if d["iso"] or "年份不明" in d["label"])
    if re.search(r"收货|入库|复点|实收|签收", text):
        values.extend(("收货数量", m[0]) for m in QUANTITY.finditer(text))
    for m in MONEY.finditer(text):
        amount = Decimal(m[1].replace(",", "").replace("，", "") + (m[2] or ""))
        values.append(("金额", f"{amount * (10000 if m[3] else 1):.2f} {CURRENCY.get(m[4], m[4])}"))
    if not (roles or mentions or refs or when or values):
        return None
    subject = SUBJECT.search(text)
    # 编号只限本句，不把页首合同编号或上页主体擅自补到后文。
    anchor = ""
    if len(refs) == 1:
        anchor = refs[0]
    elif not refs and not roles:
        if subject:
            anchor = subject[1]
        elif len(mentions) == 1:
            anchor = mentions[0]
    return dict(roles=roles, mentions=mentions, dates=when, anchor=anchor, uncertain=uncertain,
                fields=[{"kind": k, "value": v} for k, v in dict.fromkeys(values)])


def compare(excerpts):
    groups = defaultdict(dict)
    timeline = []
    for index, row in enumerate(excerpts):
        for event in row["dates"]:
            timeline.append({"index": index, **event})
        if row["uncertain"]:
            continue
        for role in row["roles"]:
            if role["role"] in ("签约方", "合同主体", "签署方", "开票方", "收款方", "收款人"):
                groups["主体名称", row["anchor"]].setdefault(role["name"], index)
        if row["anchor"]:
            for field in row["fields"]:
                groups[field["kind"], row["anchor"]].setdefault(field["value"], index)
    differences = []
    for (kind, anchor), variants in groups.items():
        if len(variants) > 1:
            differences.append(dict(kind=kind, anchor=anchor, question=QUESTIONS[kind],
                                    variants=[{"value": k, "index": v} for k, v in variants.items()]))
    timeline.sort(key=lambda item: item["iso"] or "9999-99-99")
    return differences, timeline


def segments(text):
    for match in SENTENCE.finditer(text):
        # 跨分段的金额、否定词和主体不能按截断后的半句话解释。长句保留重叠原文供人复核。
        sentence = match[0]
        for start in range(0, len(sentence), 480):
            part = sentence[start:start + 600]
            raw = part.strip()
            if raw:
                yield raw, match.start() + start + part.index(raw), len(sentence) > 600
            if start + 600 >= len(sentence):
                break


def scan(pages, parties):
    excerpts = []
    for page in pages:
        text = page.pop("text")
        page.update(count=0, long_line=False, templates=0)
        if page["reason"]:
            continue
        for raw, offset, long_line in segments(text):
            page["long_line"] |= long_line
            if long_line:
                row = dict(roles=[], mentions=[], dates=[], anchor="", uncertain=True, fields=[])
            elif TEMPLATE.search(raw) or re.search(r"审批流程|统计表格式", raw):
                page["templates"] += 1
                row = dict(roles=[], mentions=[], dates=[], anchor="", uncertain=True, fields=[]) if PAYMENT.search(raw) else None
            else:
                row = extract(raw, parties)
            if not row:
                continue
            if len(excerpts) >= MAX_EXCERPTS:
                page["reason"] = "候选超限，本页未完成"
                break
            excerpts.append(dict(row, material_id=page["material_id"], version=page["version"],
                                 page=page["page"], offset=offset, quote=raw))
            page["count"] += 1
    differences, timeline = compare(excerpts)
    return dict(excerpts=excerpts, differences=differences, timeline=timeline)
