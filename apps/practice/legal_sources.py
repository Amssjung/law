"""独立的所内法源快照。离线只核对范围和原文，不裁定效力或准据法。"""
import hashlib
import json
import re
from datetime import date

from django.conf import settings
from django.utils import timezone

from apps.practice.model_gateway import AccessChanged
from apps.practice.models import EvidenceLink, Issue, LegalEdition

MAX_BYTES = 8_000_000
MAX_ENTRIES = 5000
KINDS = ("法律", "行政法规", "地方性法规", "规章", "司法解释", "裁判", "法规")
IDENTITY = ("jurisdiction", "identifier", "locator", "version", "language", "translation")
FIELDS = {
    "jurisdiction": 80, "authority": 200, "identifier": 200, "locator": 120, "version": 100,
    "kind": 32, "source": 500, "language": 40, "conditions": 2000, "text": 12000,
}
DATES = {"effective", "expires", "verified_on"}
INVALID = "法源包格式、必填内容或日期不符合要求"


def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(INVALID)
    return date.fromisoformat(value)


def clean(value, limit, *, optional=False):
    return (isinstance(value, str) and (optional or bool(value)) and len(value) <= limit
            and value.strip() == value and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", value))


def unique_object(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError(INVALID)
    return dict(pairs)


def fingerprint(label, through, entries):
    raw = json.dumps([label, through.isoformat(), entries], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def identity(row):
    return tuple(row[key] for key in IDENTITY)


def parse_pack(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError(INVALID)
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(data, dict) or data.keys() != {"label", "through", "entries"}:
        raise ValueError(INVALID)
    label, through, entries = data["label"], day(data["through"]), data["entries"]
    today = timezone.localdate()
    if (not clean(label, 100) or through > today or not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ENTRIES
            or (settings.APP_ENV != "test" and label.startswith("TEST-"))):
        raise ValueError(INVALID)
    seen = set()
    required = FIELDS.keys() | DATES | {"transition", "translation"}
    for row in entries:
        if (not isinstance(row, dict) or row.keys() - {"test_source_sha256"} != required
                or any(not clean(row[k], limit) for k, limit in FIELDS.items())
                or row["kind"] not in KINDS or type(row["translation"]) is not bool
                or not clean(row["transition"], 2000, optional=True)):
            raise ValueError(INVALID)
        if "test_source_sha256" in row and (
                settings.APP_ENV != "test" or not label.startswith("TEST-")
                or not isinstance(row["test_source_sha256"], str)
                or not re.fullmatch("[0-9a-f]{64}", row["test_source_sha256"])):
            raise ValueError(INVALID)
        start = day(row["effective"])
        if row["expires"] is not None and day(row["expires"]) <= start:
            raise ValueError(INVALID)
        if not through <= day(row["verified_on"]) <= today:
            raise ValueError(INVALID)
        key = identity(row)
        if key in seen:
            raise ValueError(INVALID)
        seen.add(key)
    return dict(label=label, through=through, entries=entries, digest=fingerprint(label, through, entries))


def intact(edition):
    return (edition.digest == fingerprint(edition.label, edition.through, edition.entries)
            and (settings.APP_ENV == "test" or not (
                edition.label.startswith("TEST-") or any("test_source_sha256" in row for row in edition.entries))))


def active_edition(firm_id, *, lock=False):
    editions = LegalEdition.objects
    if lock:
        editions = editions.select_for_update()
    edition = editions.filter(firm_id=firm_id, status=LegalEdition.ACTIVE).first()
    if (edition and edition.approved_at and edition.approved_by_id
            and edition.approved_by_id != edition.submitted_by_id and intact(edition)):
        return edition
    return None


def validate_query(payload):
    required = {"edition", "jurisdictions", "start", "end", "identifier", "locator", "version", "quote"}
    if not isinstance(payload, dict) or payload.keys() != required:
        raise ValueError
    regions = payload["jurisdictions"]
    if (type(payload["edition"]) is not int or not 0 < payload["edition"] < 2**63
            or not isinstance(regions, list) or not 1 <= len(regions) <= 8
            or not all(clean(r, 80) for r in regions) or len(set(regions)) != len(regions)
            or any(not clean(payload[k], FIELDS[k]) for k in ("identifier", "locator"))
            or not clean(payload["version"], 100, optional=True) or not clean(payload["quote"], 2000, optional=True)
            or day(payload["end"]) < day(payload["start"])):
        raise ValueError


def version_history(matches, start, end):
    """同一位置在本批次的版本索引。区间外只列元数据，不允许作为引文候选。"""
    history = []
    for row in matches:
        if row["translation"]:
            continue
        first, stop = row["effective"], row["expires"]
        if stop and stop <= start:
            coverage = "earlier"
        elif first > end:
            coverage = "later"
        elif first > start or (stop and stop <= end):
            coverage = "partial"
        else:
            coverage = "full"
        history.append(dict(jurisdiction=row["jurisdiction"], version=row["version"],
                            language=row["language"], effective=first, expires=stop, coverage=coverage))
    return sorted(history, key=lambda r: (r["jurisdiction"], r["effective"], r["version"], r["language"]))


def verify(edition, query):
    start, end = query["start"], query["end"]
    regions = query["jurisdictions"]
    concerns = []
    if end > edition.through.isoformat():
        concerns.append("争议时点超出本地库更新截止日，请补核后续变更。")
    if len(regions) != 1:
        concerns.append("涉及多个法域，请分别核对管辖、准据法及冲突规则。")
    matches = [r for r in edition.entries if r["jurisdiction"] in regions
               and r["identifier"] == query["identifier"] and r["locator"] == query["locator"]]
    relevant = [r for r in matches if r["effective"] <= end and (not r["expires"] or start < r["expires"])]
    if not matches:
        concerns.append("获准库中找不到该法源或原文位置，不能引用。")
    for region in regions:
        rows = [r for r in relevant if r["jurisdiction"] == region and not r["translation"]]
        if not rows:
            concerns.append(f"{region} 在该时段无可核对的原文版本。")
        elif len(rows) > 1:
            concerns.append(f"{region} 存在跨版或重叠文本，请按事实时点及过渡条款逐一核实。")
        elif rows[0]["effective"] > start or (rows[0]["expires"] and rows[0]["expires"] <= end):
            concerns.append(f"{region} 的文本未覆盖完整时段。")
    if any("test_source_sha256" in r for r in relevant):
        concerns.append("公开原页仅作离线核对，未获专业审核，不可用作办案依据。")
    if any(r["transition"] for r in relevant):
        concerns.append("涉及过渡条款，须人工核对其适用范围。")
    if any(r["translation"] for r in relevant):
        concerns.append("存在译文，请与原文逐项核对，不能以译文代替原文。")
    originals = [r for r in relevant if not r["translation"]]
    if query["version"] and not any(r["version"] == query["version"] for r in originals):
        concerns.append("指定版本与该时段的获准原文不一致。")
    # 位置只属于指定版本的原文。多处命中也显示上下文，但不替审核人选定位置。
    quote = query["quote"]
    locations = []
    if quote:
        for index, row in enumerate(relevant):
            if row["translation"] or (query["version"] and row["version"] != query["version"]):
                continue
            start_at = row["text"].find(quote)
            if start_at >= 0:
                locations.append(dict(candidate=index, start=start_at, end=start_at + len(quote),
                                      repeated=row["text"].find(quote, start_at + 1) >= 0))
    if any(hit["repeated"] for hit in locations):
        concerns.append("同一原文多处命中，请补足上下文后再次核对。")
    if quote and not locations:
        concerns.append("指定引文未在相应原文中逐字找到。")
    return dict(status="pending" if concerns else "matched", concerns=concerns, candidates=relevant,
                history=version_history(matches, start, end), locations=locations,
                checked_quote=bool(locations) and not concerns,
                next_step="请逐项核对适用前提、证据和例外。文字匹配不能证明观点成立。")


def analysis(matter, pages, query, expected):
    edition = active_edition(matter.firm_id, lock=True)
    if (edition.pk if edition else None) != expected:
        raise AccessChanged(409, "本所法源库已变更或停用，请重新阅卷")
    issues = {i.pk: dict(id=i.pk, title=i.title, evidence=[]) for i in Issue.objects.filter(matter=matter)}
    visible = {(p["material_id"], p["page"]): p["version"] for p in pages if not p["reason"]}
    links = EvidenceLink.objects.filter(issue__matter=matter, status=EvidenceLink.RECORDED)
    for link in links:
        version = visible.get((link.material_id, link.page_number))
        if version is not None and link.issue_id in issues:
            issues[link.issue_id]["evidence"].append(dict(
                material_id=link.material_id, version=version, page=link.page_number, supports=link.supports,
                scope=link.support_scope, limitation=link.limitation,
            ))
    catalog = None
    if edition:
        choices = {}
        for row in edition.entries:
            key = row["jurisdiction"], row["identifier"], row["locator"]
            choices.setdefault(key, set()).add(row["kind"])
        catalog = dict(id=edition.pk, label=edition.label, through=edition.through.isoformat(),
                       approved_at=edition.approved_at.isoformat(),
                       choices=list(choices), kinds=[sorted(kinds) for kinds in choices.values()])
    return dict(matter_type=matter.matter_type, issues=list(issues.values()), catalog=catalog,
                verification=verify(edition, query) if edition and query else None)
