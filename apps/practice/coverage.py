"""按原件页序核对覆盖。解析成功不代表内容已获证实。"""
import re
from collections import Counter

from apps.practice.models import MaterialPage, MaterialRecord, ParseJob

REASONS = {
    "blank": "空白页",
    "failed": "解析失败",
    "missing": "缺页",
    "encoding": "文本编码异常",
    "scan": "扫描或图形页，OCR 未启用",
    "unreadable": "OCR 未识别出文字",
    "ocr_error": "OCR 执行失败",
    "low": "OCR 低置信，待核",
    "ocr": "OCR 候选，待核",
    "unit": "表格单位不明确",
    "legacy": "旧版解析，待核",
    "count": "页数不一致，位置待核",
}
COLUMNS = re.compile(r"\s*[|｜\t]\s*| {2,}")
UNIT = re.compile(r"人民币|美元|港元|欧元|元|万元|[¥￥$]|\b(?:USD|CNY|RMB|EUR|HKD)\b", re.I)
AMOUNT = re.compile(r"金额|价款|单价|合计|amount|price|total", re.I)


def table_rows(text):
    """仅定位显式分栏，保留原始行号。不跨页补单位或折算金额。"""
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        cells = COLUMNS.split(line.strip().strip("|｜"))
        if len(cells) >= 2 and sum(bool(c) for c in cells) >= 2:
            rows.append({"line": number, "columns": len(cells)})
    return rows


def locate_tables(pages):
    previous = None
    for page in pages:
        info = page.inspection
        rows = table_rows(page.text)
        if not rows:
            previous = None
            continue
        lines = page.text.splitlines()
        table = "\n".join(lines[r["line"] - 1] for r in rows)
        adjacent = previous and previous[0] == rows[0]["columns"]
        if adjacent:
            info["possible_continuation"] = page.page_number - 1
        monetary = bool(AMOUNT.search(table) or (adjacent and previous[1]))
        previous = (rows[-1]["columns"], monetary)
        info["rows"] = rows
        if monetary and not UNIT.search(table) and not info.get("reason"):
            info["reason"] = "unit"
            page.status = MaterialPage.NEEDS_CHECK


def complete(materials, pages):
    numbers = {}
    for page in pages:
        if page.status != MaterialPage.EXTRACTED or not page.text.strip():
            return False
        numbers.setdefault(page.material_id, set()).add(page.page_number)
    for material in materials:
        actual = numbers.get(material.pk, set())
        if not actual or material.parse_status != MaterialRecord.PARSE_PARSED:
            return False
        if material.content_type == "application/pdf":
            if len(actual) != material.expected_pages or min(actual) != 1 or max(actual) != len(actual):
                return False
    return True


def page_details(material, rows):
    expected = material.expected_pages
    is_pdf = material.content_type == "application/pdf"
    numbers = set(rows)
    if is_pdf and expected:
        numbers.update(range(1, expected + 1))
    details = []
    for number in sorted(numbers):
        page = rows.get(number)
        info = page.inspection if page else {}
        reason = info.get("reason", "")
        if page is None:
            reason = "missing"
        elif is_pdf and (not expected or not 1 <= number <= expected):
            reason = "count" if expected else "legacy"
        elif not reason and (page.status != MaterialPage.EXTRACTED or not page.text.strip()):
            reason = "legacy"
        details.append({
            "page_number": number, "text": page.text if page else "",
            "status": MaterialPage.NEEDS_CHECK if reason else MaterialPage.EXTRACTED,
            "reason": reason, "label": REASONS.get(reason, "已提取" if not reason else "待核"),
            "rows": info.get("rows", []), "possible_continuation": info.get("possible_continuation"),
            "ocr": info.get("ocr"), "reused": bool(info.get("reused")),
        })
    return details


def describe(material):
    rows = {p.page_number: p for p in material.pages.all()}
    expected = material.expected_pages
    details = page_details(material, rows)
    counts = Counter(p["reason"] or "extracted" for p in details)
    job = material.parse_jobs.order_by("-pk").first()
    state = job.status if job else "unknown"
    return details, {
        "expected": expected, "stored": len(rows), "counts": dict(counts),
        "extracted": counts["extracted"], "check": len(details) - counts["extracted"],
        "reused": sum(p["reused"] for p in details), "job": state,
        "error": job.last_error if job and state == ParseJob.FAILED else "",
        "can_retry": state not in (ParseJob.PENDING, ParseJob.RUNNING) and (
            not expected or len(rows) != expected or len(details) != counts["extracted"]
        ),
    }
