"""来源及影响范围仅沿明确关联展开。独立方案和和解款不参与余额推算。"""
from collections import defaultdict

from django.db import transaction

from apps.accounts.models import AuditEvent
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.fulfillment import _obligations, _remaining
from apps.practice.model_access import current_materials
from apps.practice.models import (
    DecisionRecord, EvidenceLink, FactHistory, FactStatement, MaterialRecord,
    MatterStanding, PotentialMatter, SkillSuggestion,
)

REVIEW = "引用的核算余额已失效，请重新核对依据和方案"
INVALID = (409, REVIEW, None)


def remember(fact, user):
    FactHistory.objects.create(
        fact=fact, record_version=fact.record_version, body=fact.body,
        attribution=fact.attribution, status=fact.status, changed_by=user,
    )


def _visible_basis(snapshot, versions):
    if not snapshot:
        return None

    def visible(row):
        if row["material_id"] is not None and row["material_id"] not in versions:
            return {"id": row["id"], "version": row["version"], "restricted": True}
        return row

    return {"claim": visible(snapshot["claim"]), "receipts": [visible(r) for r in snapshot["receipts"]]}


def _input(fact):
    return {
        "id": fact.pk, "version": fact.record_version, "amount": str(fact.amount),
        "currency": fact.currency, "attribution": fact.attribution,
        "material_id": fact.source_material_id, "page": fact.source_page,
        "material_version": fact.source_material.version_number if fact.source_material_id else None,
    }


def balance_sources(claim, active):
    return {
        "claim": _input(claim),
        "receipts": [
            {**_input(receipt), "transaction_id": txn.pk, "amount": str(txn.amount)}
            for txn, receipt in active
        ],
    }


def basis_for(matter_id, payload, previous=None):
    """一轮核算一个独立 ID。修订已有依赖时不能默默丢掉它。"""
    key = payload.get("basis_balance_id", previous)
    if key is None and previous is None:
        return None, None
    if type(key) is not int or not 0 < key < 2 ** 63:
        return None, (400, "请选择有效的核算余额", None)
    row = FactStatement.objects.select_for_update().filter(pk=key, matter_id=matter_id, origin="balance").first()
    if not row:
        return None, (404, HIDDEN, None)
    if row.status != FactStatement.CONFIRMED or not row.balance_sources:
        return None, INVALID
    return row, None


def needs_review(decision, *, lock=False):
    if not decision.basis_balance_id:
        return False
    rows = FactStatement.objects
    if lock:
        rows = rows.select_for_update()
    return not rows.filter(
        pk=decision.basis_balance_id, matter_id=decision.matter_id, origin="balance",
        status=FactStatement.CONFIRMED, balance_sources__isnull=False,
    ).exists()


@transaction.atomic
def trace(user, matter_id):
    matter = matter_for_member(user, matter_id)
    if not matter or matter.status != PotentialMatter.FILED:
        return 404, HIDDEN, None
    PotentialMatter.objects.select_for_update().only("pk").get(pk=matter_id)
    if not matter_for_member(user, matter_id):
        return 404, HIDDEN, None
    held = MaterialRecord.objects.filter(matter=matter, firm=matter.firm, state=MaterialRecord.HELD)
    versions = dict(held.values_list("pk", "version_number"))
    current = set(current_materials(matter).values_list("pk", flat=True))
    facts, balances = [], []
    decisions = list(DecisionRecord.objects.filter(matter=matter).order_by("pk"))
    drafts = defaultdict(list)
    # 仅计指标的草稿没有目标 ID，不尝试还原关联或留存正文。
    for target, event in AuditEvent.objects.filter(
        firm=matter.firm, target_type="decision", action="decision.draft",
        target_id__in=[d.pk for d in decisions],
    ).values_list("target_id", "id"):
        drafts[target].append(event)
    dependents = defaultdict(list)
    for decision in decisions:
        dependents[decision.basis_balance_id].append({
            "id": decision.pk, "version": decision.record_version, "status": decision.status,
            "draft_events": drafts[decision.pk],
        })
    rows = FactStatement.objects.filter(matter=matter).prefetch_related("history").order_by("pk")
    for fact in rows:
        if fact.origin == "balance":
            balances.append({
                "id": fact.pk, "amount": str(fact.amount), "currency": fact.currency,
                "current": fact.status == FactStatement.CONFIRMED and bool(fact.balance_sources),
                "sources": _visible_basis(fact.balance_sources, versions), "decisions": dependents[fact.pk],
            })
            continue
        visible = fact.source_material_id is None or fact.source_material_id in versions
        facts.append({
            "id": fact.pk, "kind": fact.kind, "version": fact.record_version, "status": fact.status,
            "attribution": fact.attribution, "body": fact.body if visible else "",
            "amount": str(fact.amount) if visible and fact.amount is not None else None, "currency": fact.currency,
            "suggestion": fact.accepted_from_id if visible else None,
            "material_id": fact.source_material_id if visible else None,
            "material_version": versions.get(fact.source_material_id), "page": fact.source_page if visible else None,
            "historical_source": bool(fact.source_material_id and fact.source_material_id not in current),
            "history": [{"version": h.record_version, "body": h.body, "attribution": h.attribution,
                         "status": h.status, "changed_at": h.changed_at.isoformat()}
                        for h in fact.history.all()] if visible else [],
        })
    candidates = SkillSuggestion.objects.filter(matter=matter, material_id__in=current).values(
        "id", "kind", "candidate", "status", "material_id", "material_version", "page_number",
        "support_quote", "relation", "unknown",
    )
    evidence = EvidenceLink.objects.filter(issue__matter=matter, material_id__in=versions).select_related("issue")
    standing = MatterStanding.objects.filter(matter=matter).first()
    settlement = None
    if standing and standing.settlement_amount is not None:
        settlement = {
            "amount": str(standing.settlement_amount), "currency": standing.settlement_currency,
            "remaining": str(_remaining(standing, _obligations(matter))), "fixed": standing.settlement_fixed,
        }
    return 200, "", {
        "entities": {"client": matter.client_party, "counterparty": matter.counterparty, "related": matter.related_parties},
        "facts": facts, "candidates": list(candidates),
        "evidence": [{"id": e.pk, "issue": e.issue.title, "material_id": e.material_id,
                      "material_version": versions[e.material_id], "page": e.page_number, "status": e.status,
                      "historical": e.material_id not in current, "supports": e.supports,
                      "scope": e.support_scope, "limitation": e.limitation} for e in evidence],
        "balances": balances, "unlinked": [d["id"] for d in dependents[None]], "settlement": settlement,
    }
