"""本案文本检索。分数只用来排列原文，不代表证据支持度。"""
import math
import re
import unicodedata
from dataclasses import dataclass, field

WINDOW = 600
OVERLAP = 160
TOPICS = (
    r"付款|货款|尾款|结清|付清|汇款|转账|收款|入账|到账|清偿|结算",
    r"送达|妥投|送交|签收日期|收悉",
    r"入库|复点|收货|实收|清点|短少|点收",
    r"发票|开票|票据",
    r"验收|质量|检验|不合格|瑕疵",
    r"解除|解约|终止",
    r"授权|代理权|委托权限",
)
NEGATIVE = re.compile(r"并未|尚未|从未|未能|未[付收签到入获交履通过开]|没有|否认|不属|不符|不足|未予|拒绝|退回|仅见|短少|不合格|撤销|无权|不予|未结")
TEMPLATE = re.compile(r"表格留空|空白模板|填报指南|仅供参考|样表|示例格式")
SEPARATOR = re.compile(r"\s+")
NUMBER = re.compile(r"(?<=\d)[,，](?=\d{3}(?:\D|$))")


@dataclass(frozen=True)
class Source:
    key: int
    version: int
    page: int | None
    name: str
    text: str = field(repr=False)
    revision: int = 0


def windows(sources):
    for source in sources:
        for pos in range(0, len(source.text), WINDOW - OVERLAP):
            text = source.text[pos:pos + WINDOW]
            if text.strip():
                yield source, pos, text
            if pos + WINDOW >= len(source.text):
                break


def normalize(text):
    compact = SEPARATOR.sub("", unicodedata.normalize("NFKC", text).casefold())
    return NUMBER.sub("", compact)


def grams(text):
    return {text[i:i + 2] for i in range(len(text) - 1)}


def topics(text):
    return {i for i, pattern in enumerate(TOPICS) if re.search(pattern, text)}


def exact_pattern(query):
    left = r"(?<![a-z0-9])" if query[0].isascii() and query[0].isalnum() else ""
    right = r"(?![a-z0-9])" if query[-1].isascii() and query[-1].isalnum() else ""
    if query[0].isdigit():
        left += r"(?<!\d\.)"
    if query[-1].isdigit():
        right += r"(?!\.\d)"
    return re.compile(left + re.escape(query) + right)


def exact_match(pattern, text, source, offset, length):
    # 分段处不能把半个流水号或金额当成完整号码，边界附近由重叠段判断。
    for match in pattern.finditer(text):
        if offset and match.start() < 5:
            continue
        if offset + length < len(source.text) and match.end() > len(text) - 5:
            continue
        return True
    return False


def rank(query, chunks, mode, vectors, limit):
    needle = normalize(query)
    pattern = exact_pattern(needle)
    words = grams(needle)
    fields = topics(needle)
    # 去掉同义词及问句套语后，剩余的实体词片段提高同一主体的优先级。
    anchors = grams(re.sub("|".join((*TOPICS, "项目|是否|已经|情况|数量|时间|日期")), " ", needle).strip())
    scores = []
    for i, (source, offset, raw) in enumerate(chunks):
        text = normalize(raw)
        exact = exact_match(pattern, text, source, offset, len(raw))
        shared = words & grams(text)
        lexical = len(shared) / max(len(words), 1)
        semantic = math.sumprod(vectors[0], vectors[i + 1]) if vectors is not None else 0
        topic = bool(fields & topics(text))
        anchored = bool(anchors & shared)
        alternative = topic and (anchored or not anchors)
        if mode == "exact":
            score = float(exact)
        elif mode == "keyword":
            score = float(exact) + lexical
        elif mode == "vector":
            score = semantic if semantic >= .45 else 0
        else:
            # 在全部片段中独立找同主题异措辞，不能只重排向量前几名。
            score = (2 * int(exact) + lexical + (semantic if semantic >= .45 else 0)
                     + 1.5 * int(alternative) + .3 * int(anchored))
            if not exact and not alternative and lexical < .34 and semantic < .45:
                score = 0
            if TEMPLATE.search(text):
                score *= .12
        if score > 0:
            caution = bool(NEGATIVE.search(text))
            priority = caution and (alternative or exact or lexical >= .5) and not TEMPLATE.search(text)
            scores.append((score, priority, caution, i))
    scores.sort(key=lambda row: -row[0])
    if mode == "hybrid" and limit >= 2:
        # 为另一类措辞留出位置。否定提示不等同于反驳，仍须人工判断。
        if scores and scores[0][1]:
            alternate = next((r for r in scores if not r[2] and not TEMPLATE.search(chunks[r[3]][2])), None)
        else:
            alternate = next((r for r in scores if r[1]), None)
        if alternate:
            scores.remove(alternate)
            scores.insert(1, alternate)
    found = []
    seen = set()
    for _, _, caution, i in scores:
        source, offset, raw = chunks[i]
        identity = (source.key, source.page, caution if mode == "hybrid" else None)
        if identity in seen:
            continue
        seen.add(identity)
        found.append({
            "id": source.key, "version": source.version, "page": source.page, "name": source.name,
            "offset": offset, "quote": raw, "caution": caution, "template": bool(TEMPLATE.search(raw)),
        })
        if len(found) == limit:
            break
    return found
