"""许可仅覆盖本庭材料包。检索只在当前请求内执行，不向模型、向量库或队列传递发言。"""
import hashlib
import json
import re
from collections import Counter
from time import perf_counter

from django.db.models import F

from apps.practice import ranking
from apps.practice.amount_mentions import separate_amounts
from apps.practice.model_access import active_actor, current_materials
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import MaterialPage
from apps.practice.retrieval import check_restore

BATCH = re.compile(r"第[一二三四五六七八九十百零两\d]{1,8}批")
IDENTIFIER = re.compile(r"(?<![a-z0-9_-])(?=[a-z0-9_-]*[0-9])[a-z][a-z0-9_-]{2,64}(?![a-z0-9_-])")
DOCUMENT = re.compile(r"证据\s*([0-9]{1,9})(?!\d)")
NUMBER = re.compile(r"(?<![a-z0-9])\d+(?:\.\d+)?(?![a-z0-9])")
MAX_PAGES = 200
MAX_CHARS = 500_000
LIMIT = 4


def approved_pages(hearing):
    return MaterialPage.objects.filter(
        material__in=current_materials(hearing.matter), status=MaterialPage.EXTRACTED,
        material__hearing_pack_items__hearing=hearing, material__hearing_pack_items__approved=True,
        material__hearing_pack_items__page_number=F("page_number"),
    ).exclude(text="").order_by("material_id", "page_number")


def read_pack(hearing):
    check_restore()
    pages = []
    size = 0
    for page in approved_pages(hearing).select_related("material")[:MAX_PAGES + 1]:
        size += len(page.text)
        if len(pages) == MAX_PAGES or size > MAX_CHARS:
            return [], True
        if not page.text.strip():
            continue
        label = DOCUMENT.search(page.text)
        locator = f"第 {page.page_number} 页"
        if label:
            locator = f"证据 {label[1]} {locator}"
        pages.append(dict(material_id=page.material_id, page_number=page.page_number,
                          version=page.material.version_number, name=page.material.original_name,
                          locator=locator, text=page.text))
    return pages, False


def relevant(query, text):
    # 明示编号、批次、金额须同时存在。不能用近似号、局部数串或另一批货物补足。
    for pattern in (IDENTIFIER, BATCH, NUMBER):
        expected = set(pattern.findall(query))
        if expected and not expected.issubset(pattern.findall(text)):
            return False
    if "签收" in query and "验收" in query and "检验记录" in text:
        return True
    if query in text:
        return True
    common = ranking.grams(query) & ranking.grams(text)
    common -= {"是否", "情况", "关于", "请问", "没有", "已经", "收到", "确认", "核对", "说明", "本案"}
    if not common:
        return False
    if IDENTIFIER.search(query):
        return True
    if BATCH.search(query):
        return bool(re.search(r"收到|签收|送到|交付|收货|到货|包装", query)
                    and re.search(r"收到|签收|交付|到货|包装", text)) or len(common - ranking.grams(BATCH.search(query)[0])) >= 2
    return len(common) >= 2 or any(word in common for word in ("签收", "验收", "付款", "发票", "授权", "送达"))


def candidates(source, expected, anchored):
    # 单一编号的材料保留上下文。多个编号或批次不能互借同页的叙述。
    if not expected:
        compact = ranking.normalize(source.text) if anchored else ""
        if not any(len(set(pattern.findall(compact))) > 1 for pattern in (IDENTIFIER, BATCH)):
            for chunk in ranking.windows([source]):
                yield chunk, ranking.normalize(chunk[2])
            return
    # 对带金额的问题按原文句界取证。宁可漏召回，也不能拿另一笔订单的金额补足。
    if any(unit is None for _, unit in expected):
        return
    for clause in re.finditer(r"[^。！？；;\r\n]+[。！？；;]?", source.text):
        raw = clause[0]
        if len(raw) > ranking.WINDOW:
            continue
        masked, values = separate_amounts(raw)
        compact = ranking.normalize(masked if expected else raw)
        if any(len(set(pattern.findall(compact))) > 1 for pattern in (IDENTIFIER, BATCH)):
            continue
        if not expected or Counter(values) == expected:
            yield (source, clause.start(), raw), compact


def matches(query, pages):
    needle = ranking.normalize(query)
    if len(needle) < 2 or not re.search(r"[\w]", needle):
        return []
    masked, values = separate_amounts(query)
    expected = Counter(values)
    guard = ranking.normalize(masked) if expected else needle
    anchored = bool(IDENTIFIER.search(guard) or BATCH.search(guard))
    chunks = []
    locators = {}
    for page in pages:
        source = ranking.Source(page["material_id"], page["version"], page["page_number"], page["name"], page["text"])
        locators[source.key, source.page] = page["locator"]
        for chunk, compact in candidates(source, expected, anchored):
            if relevant(guard, compact):
                chunks.append(chunk)
    terms = needle + ("检验记录" if "签收" in needle and "验收" in needle else "")
    hits = ranking.rank(terms, chunks, "keyword", None, len(chunks)) if chunks else []
    # 在相近表述中给含否定的材料保留一个位置，否定词本身不代表反证成立。
    if hits:
        other = next((row for row in hits if row["caution"] != hits[0]["caution"]), None)
        if other:
            hits.remove(other)
            hits.insert(1, other)
    for row in hits:
        row["locator"] = locators[row["id"], row["page"]]
    return hits[:LIMIT]


def pack_digest(pages):
    data = json.dumps(pages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def public_prompt(prompt):
    return {k: v for k, v in prompt.items() if k != "_pack"} if prompt else None


def review(hearing, user, session, query, builder):
    started = perf_counter()
    pages, limited = read_pack(hearing)
    hits = matches(query, pages)
    selected = [dict(text=row["quote"], locator=row["locator"]) for row in hits]
    prompt = builder(query, selected)
    # 特定提示只能引用实际返回的片段，不能引用同页其他未展示的段落。
    if not hits:
        prompt = dict(headline="未取得可核对的出处，请人工查阅。",
                      detail="材料包超出检索范围，请缩小范围。" if limited else "获准的当前页中未找到可靠匹配，不能据此认定事实。",
                      queue="请核对材料是否已加入本庭、页码和版本是否有效", citations=[])
    else:
        if not prompt["citations"]:
            prompt["headline"] = "有相关原文，请核对主体、数字和上下文。"
        prompt["citations"] = list(dict.fromkeys([*prompt["citations"], *(row["locator"] for row in hits)]))
    # 不缓存案卷全文。交付前复查原页和登录设备，换版或撤权就丢弃本次结果。
    if (pages, limited) != read_pack(hearing):
        raise AccessChanged(409, "材料包已变化，请重新核对")
    if not active_actor(user, session):
        raise AccessChanged(403, "庭审会话已失效")
    return dict(**prompt, sources=hits, limited=limited, _pack=pack_digest(pages),
                retrieval_ms=round((perf_counter() - started) * 1000, 2))


def still_current(hearing, prompt):
    if not prompt:
        return True
    try:
        pages, limited = read_pack(hearing)
    except AccessChanged:
        return False
    if limited != prompt["limited"] or pack_digest(pages) != prompt.get("_pack"):
        return False
    current = {(page["material_id"], page["page_number"], page["version"]): page for page in pages}
    for row in prompt["sources"]:
        page = current.get((row["id"], row["page"], row["version"]))
        if (not page or page["name"] != row["name"] or page["locator"] != row["locator"]
                or not page["text"].startswith(row["quote"], row["offset"])):
            return False
    return True
