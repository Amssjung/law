import re
from io import BytesIO

from pypdf import PdfReader

from apps.practice.models import Deadline, MaterialPage, MaterialRecord, WorkTask

PARSER_VERSION = "m2-text-2"
PAGE_MARK = re.compile(r"第\s*(\d+)\s*页")
DEADLINE_LINE = re.compile(r"期限|七日内|起算")


def extract_pages(data: bytes, content_type: str) -> list[tuple[int, str, str]]:
    if content_type == "application/pdf":
        return _pdf_pages(data)
    return _text_pages(data)


def _text_pages(data: bytes) -> list[tuple[int, str, str]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return [(1, "", MaterialPage.NEEDS_CHECK)]
    stripped = text.strip()
    if not stripped:
        return [(1, "", MaterialPage.NEEDS_CHECK)]
    marks = PAGE_MARK.findall(stripped)
    page_number = int(marks[0]) if len(set(marks)) == 1 else 1
    return [(page_number, text, MaterialPage.EXTRACTED)]


def _pdf_pages(data: bytes) -> list[tuple[int, str, str]]:
    reader = PdfReader(BytesIO(data))
    if not reader.pages:
        return [(1, "", MaterialPage.NEEDS_CHECK)]
    pages = []
    for index, page in enumerate(reader.pages, start=1):
        extracted = page.extract_text() or ""
        if extracted.strip():
            pages.append((index, extracted, MaterialPage.EXTRACTED))
        else:
            pages.append((index, "", MaterialPage.NEEDS_CHECK))
    return pages


def apply_extracted_text(material: MaterialRecord, pages: list[tuple[int, str, str]]) -> None:
    """Keep the original text and page location. Do not turn wording into a conclusion."""
    material.pages.all().delete()
    MaterialPage.objects.bulk_create(
        [
            MaterialPage(material=material, page_number=number, text=text, status=status)
            for number, text, status in pages
        ]
    )
    for number, text, _status in pages:
        for line in text.splitlines():
            _flag_deadline_line(material, line, number)
    material.parse_status = (
        MaterialRecord.PARSE_NEEDS_CHECK
        if any(status == MaterialPage.NEEDS_CHECK for _number, _text, status in pages)
        else MaterialRecord.PARSE_PARSED
    )
    material.save(update_fields=["parse_status"])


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
