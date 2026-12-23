"""AI-6/7/10。阅卷不保存报告，显式回复单独登记，不向模型发送案情。"""
import re
from collections import defaultdict

from django.db import transaction
from django.db.models import Count, Sum
from django.db.models.functions import Length

from apps.practice import coverage, inquiries, legal_sources, reading_rules
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.fulfillment import _obligations, _remaining
from apps.practice.model_access import active_actor, current_materials
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import FactStatement, MaterialPage, MaterialRecord, MatterStanding, PotentialMatter
from apps.practice.retrieval import check_restore

MAX_PAGES = 10000
MAX_CHARS = 4_000_000
OVERSIZE = "超出首轮阅卷容量，本次未交付报告，请分卷人工核对"


def sources(matter):
    documents = list(current_materials(matter).order_by("pk")[:MAX_PAGES + 1])
    if sum(m.expected_pages or 1 for m in documents) > MAX_PAGES:
        raise AccessChanged(422, OVERSIZE)
    query = MaterialPage.objects.filter(material_id__in=[m.pk for m in documents])
    size = query.aggregate(n=Count("pk"), chars=Sum(Length("text")))
    if size["n"] > MAX_PAGES or (size["chars"] or 0) > MAX_CHARS:
        raise AccessChanged(422, OVERSIZE)
    rows = defaultdict(dict)
    revisions = []
    for row in query.order_by("material_id", "page_number").iterator(chunk_size=64):
        rows[row.material_id][row.page_number] = row
        revisions.append(row.pk)
    pages, files = [], []
    for m in documents:
        details = coverage.page_details(m, rows[m.pk])
        files.append(dict(id=m.pk, name=m.original_name, version=m.version_number, expected=m.expected_pages,
                          status=m.parse_status, stored=len(rows[m.pk])))
        for item in details:
            reason = item["label"] if item["reason"] else ""
            if m.parse_status not in (MaterialRecord.PARSE_PARSED, MaterialRecord.PARSE_NEEDS_CHECK):
                reason = "解析尚未完成"
            pages.append(dict(material_id=m.pk, version=m.version_number, page=item["page_number"],
                              reason=reason, text="" if reason else item["text"], reused=item["reused"],
                              continuation=item["possible_continuation"], table_rows=len(item["rows"])))
    if len(pages) > MAX_PAGES or sum(len(p["text"]) for p in pages) > MAX_CHARS:
        raise AccessChanged(422, OVERSIZE)
    parties = [matter.client_party, matter.counterparty, *re.split(r"[、,，;；\n]", matter.related_parties or "")]
    return files, pages, tuple(dict.fromkeys(s.strip() for s in parties if s.strip())), revisions


def financial_context(matter, pages):
    """仅展示有当前来源的正式记录。金额不同本身不构成冲突。"""
    visible = {(p["material_id"], p["page"]): p["version"] for p in pages if not p["reason"]}
    facts = {}
    balances = []
    for f in FactStatement.objects.filter(matter=matter, amount__isnull=False).order_by("id"):
        if f.status == FactStatement.SUPERSEDED:
            continue
        if f.origin == "balance":
            if f.status == FactStatement.CONFIRMED and f.balance_sources:
                balances.append(f)
            continue
        if f.source_material_id and (f.source_material_id, f.source_page) not in visible:
            continue
        facts[f.pk] = f

    def amount(row, label, basis=None):
        return dict(id=row.pk, label=label, amount=str(row.amount), currency=row.currency,
                    source=row.source_material_id, page=row.source_page, basis=basis or [])

    items = []
    for f in facts.values():
        if f.kind == FactStatement.CLIENT_CLAIM:
            items.append(amount(f, "客户陈述"))
        elif f.direction == "income":
            label = {"this_matter": "本案收入", "unrelated": "他案或无关收入"}.get(f.attribution, "收入归属待核")
            items.append(amount(f, label if f.status == FactStatement.CONFIRMED else "收入待确认"))
    for balance in balances:
        basis = balance.balance_sources
        rows = [basis["claim"], *basis["receipts"]]
        if all(r["id"] in facts and facts[r["id"]].record_version == r["version"]
               and (r["material_id"] is None or visible.get((r["material_id"], r["page"])) == r["material_version"])
               for r in rows):
            items.append(amount(balance, "有效核算余额", [r["id"] for r in rows]))
    standing = MatterStanding.objects.filter(matter=matter).first()
    if standing and standing.settlement_amount is not None:
        for label, value in (("和解金额", standing.settlement_amount),
                             ("剩余待核款", _remaining(standing, _obligations(matter)))):
            items.append(dict(id=standing.pk, label=label, amount=str(value), currency=standing.settlement_currency,
                              source=None, page=None, basis=[]))
    return items


def review_volume(user, session, matter_id, query=None, *, reply=None):
    def authorized():
        check_restore()
        current = matter_for_member(user, matter_id)
        if not current or current.status != PotentialMatter.FILED or not active_actor(user, session):
            raise AccessChanged(404, HIDDEN)
        return current

    try:
        matter = authorized()
        edition = legal_sources.active_edition(matter.firm_id)
        expected = edition.pk if edition else None
        if query is not None:
            try:
                legal_sources.validate_query(query)
            except ValueError:
                return 400, "请核对法域、日期范围、法源标识及原文位置", None
            if query["edition"] != expected:
                return 409, "本所法源库已变更或停用，请重新阅卷", None
        snapshot = sources(matter)
        files, original, parties, _ = snapshot
        pages = [p.copy() for p in original]
        report = reading_rules.scan(pages, parties)
        scanned = sum(not p["reason"] for p in pages)
        complete = bool(files) and scanned == len(pages) and not any(p["long_line"] for p in pages) and all(
            f["expected"] and f["expected"] == f["stored"] and f["status"] == MaterialRecord.PARSE_PARSED
            for f in files
        )
        with transaction.atomic():
            PotentialMatter.objects.select_for_update().only("pk").filter(pk=matter_id).first()
            current = authorized()
            if sources(current) != snapshot:
                raise AccessChanged(409, "材料或主体已变化，本次报告已丢弃，请重新阅卷")
            amounts = financial_context(current, pages)
            legal = legal_sources.analysis(current, pages, query, expected)
            follow_up = inquiries.review(user, current, report, snapshot, complete,
                                         [current.team_id, current.matter_type, expected, legal["issues"], amounts], reply)
            final = authorized()
            if reply is not None and (sources(final) != snapshot or final.team_id != current.team_id
                                      or final.matter_type != current.matter_type
                                      or financial_context(final, pages) != amounts
                                      or legal_sources.analysis(final, pages, query, expected) != legal):
                raise AccessChanged(409, inquiries.STALE)
            return 200, "", dict(report, files=files, pages=pages, scanned=scanned, complete=complete,
                                 amounts=amounts, legal=legal, inquiries=follow_up)
    except AccessChanged as change:
        return change.response
