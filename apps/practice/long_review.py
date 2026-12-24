"""R4 原页分段与增量摘要。候选只参与整理，跨段异议另查原文。"""
import re
from collections import defaultdict
from copy import copy

from apps.practice import reading_rules
from apps.practice.ranking import TEMPLATE

BOUNDARY = re.compile(r"[。！？!?]+[”’」』]*[ \t\r\n]*|[\r\n]+")
DELIVERY = re.compile(r"(第[一二三四五六七八九十百0-9]{1,8}批)(?:次)?(?:货物)?(已(?:经)?|尚未|未)(签收|交付|发货|入库)")
CONDITIONAL = re.compile(r"如果|只有|假设|预计|计划|拟于|尚待|据说|可能|并非|不排除|没有证据|未能证明|不能证明")


def split(text, fits):
    """仅在句末或换行切分。偏移是原始 Python 字符串中的左闭右开区间。"""
    if fits(text):
        yield 0, len(text)
        return
    start = previous = paragraph = 0
    for match in BOUNDARY.finditer(text):
        end = match.end()
        if match[0][0] in "\r\n":
            line = text[previous:match.start()].rstrip()
            if not line or line.endswith(("，", ",", "：", ":", "、")) or CONDITIONAL.search(line):
                continue
        if not fits(text[start:end]):
            if previous == start or not text[start:previous].strip():
                raise ValueError
            # 优先在段落间换批，避免把下一段的日期与其后文拆开。
            cut = paragraph if paragraph > start and fits(text[paragraph:end]) else previous
            yield start, cut
            start = cut
            if not fits(text[start:end]):
                raise ValueError
        if match[0].count("\n") >= 2:
            paragraph = end
        previous = end
    if not fits(text[start:]):
        if previous == start or not text[start:previous].strip() or not fits(text[previous:]):
            raise ValueError
        yield start, previous
        start = previous
    if not text[start:].strip():
        raise ValueError
    yield start, len(text)


def portion(pages, spans):
    """只给这次任务分配的原文，不改变数据库对象或来源页号。"""
    index = {p.pk: p for p in pages}
    result = []
    for pk, start, end in spans:
        page = copy(index[pk])
        page.text = page.text[start:end]
        result.append(page)
    return result


def annotate(rows, pages, spans):
    """按本批的引文生成可复查的结构字段。拒绝无法唯一定位的引文。"""
    index = {p.pk: p for p in pages}
    positions = {(index[pk].material_id, index[pk].page_number): (index[pk], start, end)
                 for pk, start, end in spans}
    unique = {}
    for item in rows:
        key = (item["material_id"], item["page_number"])
        page, start, end = positions[key]
        quote = item["support_quote"].strip()
        offset = page.text.find(quote, start, end)
        if not quote or offset < 0 or page.text.find(quote, offset + 1, end) >= 0:
            raise ValueError
        item = dict(item, source_offset=offset, support_quote=quote)
        info = reading_rules.extract(quote, ()) or {}
        # 记录原句中的属性，不用模型结论填补缺失字段。
        item["observed"] = dict(anchor=info.get("anchor", ""), fields=info.get("fields", []),
                                dates=[d["label"] for d in info.get("dates", [])],
                                uncertain=bool(reading_rules.UNCERTAIN.search(quote)
                                               or CONDITIONAL.search(quote) or TEMPLATE.search(quote)))
        # 同一原句的不同解读保留。仅折叠完全相同的候选。
        if item not in unique.setdefault(key, []):
            unique[key].append(item)
    return [item for group in unique.values() for item in group]


def summaries(snapshot, results, pages):
    index = {p.pk: p for p in pages}
    batches = []
    for name in sorted(snapshot["batches"], key=lambda s: int(s.rsplit("_", 1)[1])):
        rows = results[name]
        sources = []
        for pk, start, end in snapshot["spans"][name]:
            page = index[pk]
            matched = [item for item in rows if (item["material_id"], item["page_number"]) ==
                       (page.material_id, page.page_number)]
            sources.append(dict(material=page.material_id, version=page.material.version_number,
                                page=page.page_number, start=start, end=end, cited=bool(matched)))
        batches.append(dict(name=name, sources=sources, count=len(rows),
                            unresolved=sum(bool(r["unknown"] or r["observed"]["uncertain"]) for r in rows),
                            anchors=sorted({r["observed"]["anchor"] for r in rows if r["observed"]["anchor"]}),
                            dates=sorted({d for r in rows for d in r["observed"]["dates"]})))
    return batches


def opposite_actions(excerpts):
    """只提示同一明确编号、批次和动作出现相反措辞，不推断哪一方真实。"""
    groups = defaultdict(lambda: defaultdict(list))
    for i, row in enumerate(excerpts):
        text = row["quote"]
        refs = reading_rules.REFERENCE.findall(text)
        actions = DELIVERY.findall(text)
        if (len(refs) != 1 or len(actions) != 1 or row["uncertain"] or CONDITIONAL.search(text)
                or TEMPLATE.search(text)):
            continue
        batch, state, action = actions[0]
        groups[refs[0], batch, action][state.startswith("已")].append(i)
    for (_, batch, action), sides in groups.items():
        if len(sides) == 2:
            yield batch, action, sorted(sides[True] + sides[False])
