import hashlib
import json
import os
import re
import subprocess
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from apps.practice.coverage import locate_tables
from apps.practice.models import Deadline, MaterialPage, MaterialRecord, WorkTask

PARSER_VERSION = "ai3-page-3"
MAX_PAGES = 5000
PAGE_MARK = re.compile(r"第\s*(\d+)\s*页")
DEADLINE_LINE = re.compile(r"期限|七日内|起算")


def _page(number, text="", reason="", **info):
    return MaterialPage(page_number=number, text=text, inspection={"reason": reason, **info},
                        status=MaterialPage.NEEDS_CHECK if reason else MaterialPage.EXTRACTED)


def extract_pages(data, content_type, previous=None):
    if content_type == "application/pdf":
        pages = _pdf_pages(data, previous or {})
    else:
        try:
            text = data.decode("utf-8")
            if "\x00" in text:
                raise UnicodeError
        except UnicodeError:
            return [_page(1, reason="encoding")]
        marks = PAGE_MARK.findall(text)
        number = int(marks[0]) if len(set(marks)) == 1 and len(marks[0]) <= 9 else 1
        pages = [_page(number or 1, text, "" if text.strip() else "blank")]
    locate_tables(pages)
    return pages


def _fingerprint(page):
    # 包含页内容、字体、映射和资源。只比较同一材料版本链中的同一页。
    document = PdfWriter()
    document.add_page(page)
    buf = BytesIO()
    document.write(buf)
    return hashlib.sha256(PARSER_VERSION.encode() + buf.getvalue()).hexdigest()


def _read_page(page, number, old):
    if "/Contents" not in page and "/Annots" not in page:
        return _page(number, reason="blank")
    digest = _fingerprint(page)
    if (old and old.status == MaterialPage.EXTRACTED and old.inspection.get("digest") == digest
            and old.inspection.get("text_hash") == hashlib.sha256(old.text.encode()).hexdigest()):
        return _page(number, old.text, digest=digest, text_hash=old.inspection["text_hash"], reused=True)
    text = page.extract_text() or ""
    if "\x00" in text or "\ufffd" in text:
        return _page(number, reason="failed")
    # 混排扫描件可能只有页眉可提取，不能把页眉当整页。
    content = page.get_contents()
    if content is None and "/Contents" in page:
        return _page(number, reason="failed")
    graphics = content is not None and any(op in (b"Do", b"INLINE IMAGE") for _, op in content.operations)
    if graphics or not text.strip() or "/Annots" in page:
        return _page(number, text, reason="scan")
    return _page(number, text, digest=digest, text_hash=hashlib.sha256(text.encode()).hexdigest())


def _pdf_pages(data, previous):
    reader = PdfReader(BytesIO(data))
    declared = int(reader.root_object["/Pages"]["/Count"])
    if not 0 < declared <= MAX_PAGES:
        raise ValueError("无法确定页数或超过处理上限")
    actual = len(reader.pages)
    if actual != declared:
        # 页树损坏时无法确定缺口之前的页码，禁止平移后续引文。
        if actual > MAX_PAGES:
            raise ValueError("超过处理上限")
        return [_page(n, reason="count") for n in range(1, max(actual, declared) + 1)]
    pages = []
    for number in range(1, declared + 1):
        try:
            result = _read_page(reader.pages[number - 1], number, previous.get(number))
        except Exception:
            # 单页损坏不影响其他页，异常详情可能含案卷正文。
            result = _page(number, reason="failed")
        pages.append(result)
    scans = [p for p in pages if p.inspection["reason"] == "scan"]
    if scans and os.environ.get("LAW_OCR_PYTHON"):
        _recognize(data, scans)
    return pages


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("重复 OCR 字段")
    return fields


def _recognize(data, scans):
    python = Path(os.environ["LAW_OCR_PYTHON"])
    helper = Path(__file__).with_name("ocr_local.py")
    for page in scans:
        page.inspection.pop("ocr", None)
        page.inspection["reason"] = "ocr_error"
    if not python.is_absolute() or not python.is_file():
        return
    try:
        result = subprocess.run(
            [str(python), "-I", str(helper), ",".join(str(p.page_number) for p in scans)],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=600, check=True, env={k: v for k, v in os.environ.items() if k.upper() in (
                "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "LANG", "LD_LIBRARY_PATH",
            )},
        )
        if len(result.stdout) > 12_000_000:
            return
        rows = json.loads(result.stdout, object_pairs_hook=_unique_fields)
        if not isinstance(rows, dict) or rows.keys() - {str(page.page_number) for page in scans}:
            return
        for page in scans:
            item = rows.get(str(page.page_number))
            if not isinstance(item, dict) or item.keys() != {"text", "score"}:
                continue
            text, score = item["text"], item["score"]
            if (not isinstance(text, str) or len(text) > 50000 or re.search(r"[\x00\ud800-\udfff\ufffd]", text)
                    or type(score) not in (int, float) or not 0 <= score <= 1):
                continue
            page.inspection.update(ocr=item, reason="unreadable" if not text.strip() else
                                   "low" if score < 0.9 else "ocr")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return


def apply_extracted_text(material, pages):
    """核对总量后提交。未核 OCR 只进检查清单，不写入原文、期限和事实。"""
    rows = []
    for item in pages:
        if isinstance(item, MaterialPage):
            page = item
        else:
            number, text, status = item
            page = _page(number, text, "" if status == MaterialPage.EXTRACTED else "legacy")
        page.material = material
        rows.append(page)
    if not rows or (material.content_type == "application/pdf"
                    and [p.page_number for p in rows] != list(range(1, len(rows) + 1))):
        raise ValueError("页序不完整")
    kept = {p.page_number for p in rows if p.inspection.get("reused") and material.expected_pages
            and p.status == MaterialPage.EXTRACTED}
    material.pages.exclude(page_number__in=kept).delete()
    MaterialPage.objects.bulk_create([p for p in rows if p.page_number not in kept])
    if kept:
        saved = {p.page_number: p for p in material.pages.select_for_update().filter(page_number__in=kept)}
        for page in rows:
            if page.page_number in kept:
                current = saved[page.page_number]
                if current.text != page.text or current.status != page.status:
                    raise ValueError("补算期间原页变化")
                current.inspection = page.inspection
        MaterialPage.objects.bulk_update(saved.values(), ["inspection"], batch_size=200)
    for page in rows:
        if page.status == MaterialPage.EXTRACTED and page.page_number not in kept:
            for line in page.text.splitlines():
                _flag_deadline_line(material, line, page.page_number)
    material.expected_pages = len(rows)
    material.parse_status = (
        MaterialRecord.PARSE_NEEDS_CHECK if any(p.status != MaterialPage.EXTRACTED for p in rows)
        else MaterialRecord.PARSE_PARSED
    )
    material.save(update_fields=["parse_status", "expected_pages"])


def _flag_deadline_line(material: MaterialRecord, line: str, page_number: int) -> None:
    cleaned = " ".join(line.split())
    if not cleaned or not DEADLINE_LINE.search(cleaned):
        return
    trigger = cleaned[:200]
    deadline, _created = Deadline.objects.get_or_create(
        matter=material.matter,
        source_material=material,
        source_page=page_number,
        trigger_event=trigger,
        defaults={
            "original_timezone": "Asia/Shanghai",
            "official_due_date": None,
            "verification_status": Deadline.UNVERIFIED,
        },
    )
    if deadline.official_due_date is not None or deadline.verification_status != Deadline.UNVERIFIED:
        return
    WorkTask.objects.get_or_create(
        matter=material.matter,
        deadline=deadline,
        kind=WorkTask.VERIFY,
        defaults={"title": deadline_task_title(deadline), "status": WorkTask.OPEN},
    )


def deadline_task_title(deadline: Deadline) -> str:
    material = deadline.source_material
    if material is None:
        return f"核实期限：{deadline.trigger_event}"[:200]
    name = material.original_name or f"材料{material.id}"
    page = deadline.source_page or 0
    return f"核实期限：{name} 第{material.version_number}版第{page}页 {deadline.trigger_event}"[:200]
