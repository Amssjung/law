"""Engagement, procedure, and performance stay separate through close and archive."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.accounts.roles import ASSISTANT, LAWYER
from apps.practice.access import HIDDEN, create_matter, has_role, matter_for_member
from apps.practice.models import (
    ArchiveRecord,
    BalanceReconciliation,
    CloseRecord,
    Deadline,
    FactStatement,
    HandoverRecord,
    MaterialRecord,
    MatterRestart,
    MatterStanding,
    PerformanceObligation,
    PotentialMatter,
    WorkTask,
)

HANDOVER_KINDS = {
    HandoverRecord.PAUSE,
    HandoverRecord.TERMINATE,
    HandoverRecord.LAWYER_EXIT,
    HandoverRecord.STAGE_END,
    HandoverRecord.TRANSFER,
}
PROCEDURE_VALUES = {
    MatterStanding.PROCEDURE_ONGOING,
    MatterStanding.PROCEDURE_FIRST_INSTANCE_ENDED,
    MatterStanding.PROCEDURE_APPEAL_PENDING,
    MatterStanding.PROCEDURE_UNKNOWN,
}
REMAINING_LABEL = "和解款剩余 30 万元待核实"
LOCKED = "归档版本已锁定，不能改写本案记录"
CLOSED = "本次委托已关闭，不能改写履行记录"


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _amount(value):
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount >= Decimal("1000000000000"):
            return None
        rounded = amount.quantize(Decimal("0.01"))
        return rounded if rounded == amount else None
    except (InvalidOperation, ValueError):
        return None


def _decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _date(value):
    text = _text(value)
    if not text:
        return None, None
    try:
        return date.fromisoformat(text), None
    except ValueError:
        return None, (400, "日期格式不正确", None)


def _can_work(user) -> bool:
    return has_role(user, LAWYER) or has_role(user, ASSISTANT)


def _is_assignee_lawyer(user, matter: PotentialMatter) -> bool:
    return has_role(user, LAWYER) and matter.assignee_id == user.id


def archive_locked(matter: PotentialMatter) -> bool:
    return MatterStanding.objects.filter(matter=matter, archive_locked=True).exists()


def locked_write_block(matter: PotentialMatter):
    if archive_locked(matter):
        return 403, LOCKED, None
    return None


def lock_for_write(matter: PotentialMatter):
    # All changes to the catalog and its approval serialize on the same case.
    PotentialMatter.objects.select_for_update().only("pk").get(pk=matter.pk)
    return locked_write_block(matter)


def ensure_standing(matter: PotentialMatter) -> MatterStanding:
    standing, _created = MatterStanding.objects.get_or_create(matter=matter)
    return standing


def _filed_matter(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return None, (404, HIDDEN, None)
    if matter.status != PotentialMatter.FILED:
        return None, (403, "立案后才能办理履行与归档", None)
    return matter, None


def _obligations(matter: PotentialMatter):
    return list(PerformanceObligation.objects.filter(matter=matter).order_by("id"))


def _total(items):
    return sum((item.amount for item in items), Decimal("0.00"))


def _remaining(standing: MatterStanding, items: list[PerformanceObligation]) -> Decimal:
    total = standing.settlement_amount or Decimal("0.00")
    paid = _total(item for item in items if item.status == PerformanceObligation.WRITTEN_OFF)
    return max(total, _total(items)) - paid


def remaining_label(remaining: Decimal) -> str:
    if remaining == Decimal("300000.00"):
        return REMAINING_LABEL
    if remaining == Decimal("0.00"):
        return ""
    return f"和解款剩余 {remaining:.2f} 待核实"


def _client_statement_amount(matter: PotentialMatter):
    fact = (
        FactStatement.objects.filter(matter=matter, kind=FactStatement.CLIENT_CLAIM, amount__isnull=False)
        .exclude(status=FactStatement.SUPERSEDED)
        .order_by("-id")
        .first()
    )
    return None if fact is None else fact.amount


def _reconciled_balance(matter: PotentialMatter):
    row = (
        BalanceReconciliation.objects.filter(
            matter=matter, balance__matter=matter, balance__status=FactStatement.CONFIRMED, balance__origin="balance",
        )
        .select_related("balance")
        .order_by("-balance_id")
        .first()
    )
    if row is None or row.balance.amount is None:
        return None
    return row.balance.amount


def _refresh_performance(standing: MatterStanding) -> None:
    items = _obligations(standing.matter)
    remaining = _remaining(standing, items)
    if not items and not remaining:
        status = MatterStanding.PERFORMANCE_NOT_STARTED
    elif remaining == Decimal("0.00"):
        status = MatterStanding.PERFORMANCE_PAID
    elif any(item.status == PerformanceObligation.WRITTEN_OFF for item in items):
        status = MatterStanding.PERFORMANCE_PENDING_VERIFY
    else:
        status = MatterStanding.PERFORMANCE_IN_PROGRESS
    standing.performance_status = status
    standing.updated_at = timezone.now()
    standing.save(update_fields=["performance_status", "updated_at"])
    _sync_performance_task(standing.matter, remaining)


def _sync_performance_task(matter: PotentialMatter, remaining: Decimal) -> None:
    title = remaining_label(remaining) or "核对履行凭证"
    open_tasks = WorkTask.objects.filter(matter=matter, kind=WorkTask.PERFORMANCE, status=WorkTask.OPEN)
    if remaining == Decimal("0.00"):
        open_tasks.update(status=WorkTask.DONE)
        return
    task = open_tasks.order_by("id").first()
    if task is None:
        WorkTask.objects.create(matter=matter, title=title[:200], kind=WorkTask.PERFORMANCE)
    elif task.title != title[:200]:
        task.title = title[:200]
        task.save(update_fields=["title"])


def _obligation_payload(item: PerformanceObligation) -> dict:
    return {
        "id": item.id,
        "label": item.label,
        "obligor": item.obligor,
        "amount": _decimal(item.amount),
        "currency": item.currency,
        "due_on": None if item.due_on is None else item.due_on.isoformat(),
        "condition": item.condition,
        "status": item.status,
        "voucher_material_id": item.voucher_material_id,
        "record_version": item.record_version,
    }


def _handover_payload(row: HandoverRecord) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "pause_scope": row.pause_scope,
        "reason": row.reason,
        "review_on": None if row.review_on is None else row.review_on.isoformat(),
        "contact": row.contact,
        "done_items": row.done_items,
        "pending_items": row.pending_items,
        "next_deadline": row.next_deadline,
        "materials_destination": row.materials_destination,
        "receiver_name": row.receiver_name,
        "status": row.status,
        "record_version": row.record_version,
    }


def _archive_payload(row: ArchiveRecord | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "catalog": row.catalog,
        "missing_items": row.missing_items,
        "summary": row.summary,
        "end_reason": row.end_reason,
        "known_result": row.known_result,
        "status": row.status,
        "locked": row.locked,
        "record_version": row.record_version,
    }


def standing_payload(matter: PotentialMatter, user) -> dict:
    standing = ensure_standing(matter)
    items = _obligations(matter)
    remaining = _remaining(standing, items)
    archive = ArchiveRecord.objects.filter(matter=matter).order_by("-id").first()
    close = CloseRecord.objects.filter(matter=matter).first()
    restart = MatterRestart.objects.filter(previous_matter=matter).select_related("new_matter").first()
    origin = MatterRestart.objects.filter(new_matter=matter).first()
    return {
        "matter_id": matter.id,
        "engagement_status": standing.engagement_status,
        "procedure_status": standing.procedure_status,
        "performance_status": standing.performance_status,
        "outcome": standing.outcome,
        "settlement_currency": standing.settlement_currency,
        "settlement_fixed": standing.settlement_fixed,
        "amounts": {
            "client_statement": _decimal(_client_statement_amount(matter)),
            "reconciled_balance": _decimal(_reconciled_balance(matter)),
            "settlement_amount": _decimal(standing.settlement_amount),
            "remaining_unverified": _decimal(remaining),
        },
        "remaining_label": remaining_label(remaining),
        "pause_scope": standing.pause_scope,
        "pause_reason": standing.pause_reason,
        "pause_review_on": None if standing.pause_review_on is None else standing.pause_review_on.isoformat(),
        "pause_contact": standing.pause_contact,
        "closed": standing.closed,
        "archive_locked": standing.archive_locked,
        "record_version": standing.record_version,
        "can_approve": _is_assignee_lawyer(user, matter),
        "obligations": [_obligation_payload(item) for item in items],
        "handovers": [_handover_payload(row) for row in HandoverRecord.objects.filter(matter=matter)],
        "close": None
        if close is None
        else {
            "remaining_deadlines_checked": close.remaining_deadlines_checked,
            "handover_recorded": close.handover_recorded,
            "client_notified": close.client_notified,
            "materials_returned": close.materials_returned,
            "fees_recorded": close.fees_recorded,
            "end_reason": close.end_reason,
            "known_result": close.known_result,
            "approved": close.approved_at is not None,
        },
        "archive": _archive_payload(archive),
        "restarted_matter_id": None if restart is None else restart.new_matter_id,
        "previous_matter_id": None if origin is None else origin.previous_matter_id,
        "previous_archive_id": None if origin is None else origin.previous_archive_id,
    }


def get_standing(user, matter_id: int):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    return 200, "", standing_payload(matter, user)


@transaction.atomic
def update_standing(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能改履行状态", None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    standing = MatterStanding.objects.select_for_update().get(pk=ensure_standing(matter).pk)
    if standing.closed:
        return 403, CLOSED, None
    expected = payload.get("record_version")
    if not isinstance(expected, int) or expected != standing.record_version:
        return 409, "记录已更新，请重新核对", None
    procedure = _text(payload.get("procedure_status"))
    if procedure:
        if procedure not in PROCEDURE_VALUES:
            return 400, "程序进度取值不正确", None
        standing.procedure_status = procedure
    settlement = _amount(payload.get("settlement_amount"))
    if payload.get("settlement_amount") not in (None, "") and settlement is None:
        return 400, "金额格式不正确", None
    if settlement is not None:
        currency = _text(payload.get("settlement_currency")).upper() or standing.settlement_currency
        if currency != "CNY" or standing.settlement_currency != currency:
            return 400, "目前仅支持人民币和解款，不能混用币种", None
        if settlement < _total(_obligations(matter)):
            return 400, "和解金额不能低于已登记的分期总额", None
        standing.settlement_amount = settlement
        standing.settlement_fixed = True
    standing.record_version += 1
    standing.updated_at = timezone.now()
    standing.save()
    if settlement is not None:
        _refresh_performance(standing)
    record_audit(user, "standing.update", "更新程序或和解金额", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


@transaction.atomic
def create_obligation(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能登记履行义务", None
    standing = ensure_standing(matter)
    if standing.closed:
        return 403, CLOSED, None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    label = _text(payload.get("label"))[:120]
    amount = _amount(payload.get("amount"))
    if not label:
        return 400, "请填写履行事项", None
    if amount is None or amount <= 0:
        return 400, "请填写大于零的金额", None
    due_on, date_error = _date(payload.get("due_on"))
    if date_error is not None:
        return date_error
    currency = _text(payload.get("currency")).upper() or "CNY"
    if currency != "CNY" or currency != standing.settlement_currency:
        return 400, "目前仅支持人民币和解款，不能混用币种", None
    total = _total(_obligations(matter)) + amount
    if total >= Decimal("1000000000000"):
        return 400, "分期总额超出范围", None
    if standing.settlement_fixed and total > standing.settlement_amount:
        return 400, "分期总额不能超过已确认的和解金额", None
    item = PerformanceObligation.objects.create(
        matter=matter,
        label=label,
        obligor=_text(payload.get("obligor"))[:120],
        amount=amount,
        currency=currency,
        due_on=due_on,
        condition=_text(payload.get("condition"))[:300],
    )
    if not standing.settlement_fixed:
        standing.settlement_amount = max(total, standing.settlement_amount or 0)
    standing.record_version += 1
    standing.save(update_fields=["settlement_amount", "record_version"])
    _refresh_performance(standing)
    record_audit(user, "performance.create", "登记履行义务", target_type="matter", target_id=matter.id)
    payload_out = standing_payload(matter, user)
    payload_out["created_id"] = item.id
    return 201, "", payload_out


def _obligation_for(user, obligation_id: int, *, lock=False):
    rows = PerformanceObligation.objects.select_related("matter")
    if lock:
        rows = rows.select_for_update(of=("self",))
    item = rows.filter(pk=obligation_id).first()
    if item is None or matter_for_member(user, item.matter_id) is None:
        return None
    return item


def _voucher_error(item, material_id):
    if type(material_id) is not int or not 0 < material_id < 2**63:
        return 400, "请选择本案已入卷的付款凭证", None
    material = MaterialRecord.objects.filter(
        pk=material_id, matter_id=item.matter_id, firm_id=item.matter.firm_id, state=MaterialRecord.HELD,
    ).first()
    if material is None:
        return 400, "请选择本案已入卷的付款凭证", None
    other = PerformanceObligation.objects.filter(matter_id=item.matter_id).exclude(pk=item.pk)
    if other.filter(voucher_material=material).exists() or (
        material.sha256 and other.filter(voucher_material__sha256=material.sha256).exists()
    ):
        return 409, "该付款凭证已用于其他分期，请核对本期凭证", None
    return None


@transaction.atomic
def attach_voucher(user, obligation_id: int, payload: dict):
    item = _obligation_for(user, obligation_id, lock=True)
    if item is None:
        return 404, HIDDEN, None
    matter = item.matter
    if matter.status != PotentialMatter.FILED:
        return 403, "立案后才能办理履行与归档", None
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能登记付款凭证", None
    standing = ensure_standing(matter)
    if standing.closed:
        return 403, CLOSED, None
    if item.status == PerformanceObligation.WRITTEN_OFF:
        return 409, "这项义务已经核销", None
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != item.record_version:
        return 409, "记录已更新，请重新核对", None
    material_id = payload.get("voucher_material_id") if isinstance(payload, dict) else None
    if isinstance(material_id, str) and material_id.isdecimal() and len(material_id) <= 19:
        material_id = int(material_id)
    error = _voucher_error(item, material_id)
    if error:
        return error
    item.voucher_material_id = material_id
    item.status = PerformanceObligation.VOUCHER_RECEIVED
    item.record_version += 1
    item.save(update_fields=["voucher_material", "status", "record_version"])
    _refresh_performance(standing)
    record_audit(user, "performance.voucher", "登记付款凭证", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


@transaction.atomic
def write_off(user, obligation_id: int, payload: dict):
    item = _obligation_for(user, obligation_id, lock=True)
    if item is None:
        return 404, HIDDEN, None
    matter = item.matter
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _is_assignee_lawyer(user, matter):
        return 403, "核销由承办律师确认", None
    standing = ensure_standing(matter)
    if standing.closed:
        return 403, CLOSED, None
    if item.status == PerformanceObligation.WRITTEN_OFF:
        return 200, "", standing_payload(matter, user)
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != item.record_version:
        return 409, "记录已更新，请重新核对", None
    if item.voucher_material_id is None or item.status != PerformanceObligation.VOUCHER_RECEIVED:
        return 400, "取得付款凭证后才能核销", None
    error = _voucher_error(item, item.voucher_material_id)
    if error:
        return error
    item.status = PerformanceObligation.WRITTEN_OFF
    item.written_off_by = user
    item.written_off_at = timezone.now()
    item.record_version += 1
    item.save(update_fields=["status", "written_off_by", "written_off_at", "record_version"])
    _refresh_performance(standing)
    record_audit(user, "performance.writeoff", "核销履行义务", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


def _apply_handover_status(standing: MatterStanding, row: HandoverRecord) -> None:
    if row.kind == HandoverRecord.PAUSE:
        standing.engagement_status = MatterStanding.ENGAGEMENT_PAUSED
        standing.pause_scope = row.pause_scope
        standing.pause_reason = row.reason
        standing.pause_review_on = row.review_on
        standing.pause_contact = row.contact
    elif row.kind == HandoverRecord.TRANSFER:
        standing.engagement_status = MatterStanding.ENGAGEMENT_TRANSFERRED
    elif row.kind == HandoverRecord.STAGE_END:
        standing.engagement_status = MatterStanding.ENGAGEMENT_ENDED
        standing.procedure_status = MatterStanding.PROCEDURE_FIRST_INSTANCE_ENDED
    else:
        standing.engagement_status = MatterStanding.ENGAGEMENT_ENDED
    standing.updated_at = timezone.now()
    standing.save()


def _ensure_handover_task(row: HandoverRecord) -> None:
    title = "移交待接收"
    existing = WorkTask.objects.filter(matter=row.matter, kind=WorkTask.HANDOVER, status=WorkTask.OPEN).first()
    if not HandoverRecord.objects.filter(matter=row.matter, status=HandoverRecord.UNCLAIMED).exists():
        WorkTask.objects.filter(matter=row.matter, kind=WorkTask.HANDOVER, status=WorkTask.OPEN).update(status=WorkTask.DONE)
        return
    if existing is None:
        WorkTask.objects.create(matter=row.matter, title=title, kind=WorkTask.HANDOVER)


@transaction.atomic
def create_handover(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能登记移交", None
    standing = MatterStanding.objects.select_for_update().get(pk=ensure_standing(matter).pk)
    if standing.closed:
        return 403, CLOSED, None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    kind = _text(payload.get("kind"))
    if kind not in HANDOVER_KINDS:
        return 400, "请选择移交类型", None
    reason = _text(payload.get("reason"))[:300]
    if not reason:
        return 400, "请填写移交原因", None
    review_on, date_error = _date(payload.get("review_on"))
    if date_error is not None:
        return date_error
    pause_scope = _text(payload.get("pause_scope"))[:200]
    contact = _text(payload.get("contact"))[:120]
    if kind == HandoverRecord.PAUSE and (not pause_scope or review_on is None or not contact):
        return 400, "暂缓须记录暂停范围、复查日期和联系人", None
    receiver = _text(payload.get("receiver_name"))[:120]
    row = HandoverRecord.objects.create(
        matter=matter,
        kind=kind,
        pause_scope=pause_scope,
        reason=reason,
        review_on=review_on,
        contact=contact,
        done_items=_text(payload.get("done_items")),
        pending_items=_text(payload.get("pending_items")),
        next_deadline=_text(payload.get("next_deadline"))[:200],
        materials_destination=_text(payload.get("materials_destination"))[:200],
        receiver_name=receiver,
        status=HandoverRecord.UNCLAIMED,
        created_by=user,
    )
    _apply_handover_status(standing, row)
    standing.record_version += 1
    standing.save(update_fields=["record_version"])
    _ensure_handover_task(row)
    record_audit(user, "handover.create", "登记移交清单", target_type="matter", target_id=matter.id)
    return 201, "", standing_payload(matter, user)


@transaction.atomic
def receive_handover(user, handover_id: int, payload: dict):
    row = HandoverRecord.objects.select_for_update().select_related("matter").filter(pk=handover_id).first()
    if row is None or matter_for_member(user, row.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(row.matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能确认移交接收", None
    standing = ensure_standing(row.matter)
    if standing.closed:
        return 403, CLOSED, None
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != row.record_version:
        return 409, "记录已更新，请重新核对", None
    receiver = _text(payload.get("receiver_name") if isinstance(payload, dict) else "")[:120]
    if row.status == HandoverRecord.RECEIVED:
        return 409, "该移交已签收", None
    if not receiver or receiver == "接手人":
        return 400, "请填写实际接手人", None
    row.receiver_name = receiver
    row.status = HandoverRecord.RECEIVED
    row.record_version += 1
    row.save(update_fields=["receiver_name", "status", "record_version"])
    _ensure_handover_task(row)
    record_audit(user, "handover.receive", "记录移交签收", target_type="matter", target_id=row.matter_id)
    return 200, "", standing_payload(row.matter, user)


def close_check(user, matter_id: int):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    remaining_deadlines = list(
        Deadline.objects.filter(matter=matter).exclude(verification_status=Deadline.WITHDRAWN)
        .values("id", "trigger_event", "verification_status", "official_due_date", "record_version")
    )
    unclaimed = HandoverRecord.objects.filter(matter=matter, status=HandoverRecord.UNCLAIMED).exists()
    standing = ensure_standing(matter)
    remaining = _remaining(standing, _obligations(matter))
    recorded = HandoverRecord.objects.filter(matter=matter).exists()
    return 200, "", {
        "remaining_deadlines": remaining_deadlines,
        "handover_unclaimed": unclaimed,
        "handover_recorded": recorded,
        "remaining_unverified": _decimal(remaining),
        "remaining_label": remaining_label(remaining),
        "can_close": _is_assignee_lawyer(user, matter) and recorded and not unclaimed and not remaining and not standing.closed,
    }


@transaction.atomic
def close_matter(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _is_assignee_lawyer(user, matter):
        return 403, "结案由承办律师批准", None
    standing = MatterStanding.objects.select_for_update().get(pk=ensure_standing(matter).pk)
    if standing.closed:
        return 200, "", standing_payload(matter, user)
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    required = (
        "remaining_deadlines_checked",
        "handover_recorded",
        "client_notified",
        "materials_returned",
        "fees_recorded",
    )
    if any(payload.get(field) is not True for field in required):
        return 400, "结案前须核对剩余期限、移交责任人、客户告知、材料返还和费用", None
    if not HandoverRecord.objects.filter(matter=matter).exists():
        return 400, "结案前须留下移交记录", None
    if HandoverRecord.objects.filter(matter=matter, status=HandoverRecord.UNCLAIMED).exists():
        return 400, "无人接收移交时不能结案", None
    if _remaining(standing, _obligations(matter)) > 0:
        return 400, "仍有待核履行款项，不能记为履行完毕", None
    deadlines = Deadline.objects.filter(matter=matter).exclude(verification_status=Deadline.WITHDRAWN)
    current = {str(pk): version for pk, version in deadlines.values_list("id", "record_version")}
    if current != payload.get("deadline_versions", {}):
        return 409, "剩余期限已变化，请重新核对", None
    end_reason = _text(payload.get("end_reason"))[:300]
    known_result = _text(payload.get("known_result"))[:300]
    if not end_reason or not known_result:
        return 400, "请填写结束原因和截至目前的已知结果", None
    close, _created = CloseRecord.objects.get_or_create(matter=matter)
    close.remaining_deadlines_checked = True
    close.handover_recorded = True
    close.client_notified = True
    close.materials_returned = True
    close.fees_recorded = True
    close.end_reason = end_reason
    close.known_result = known_result
    close.approved_by = user
    close.approved_at = timezone.now()
    close.record_version += 1
    close.save()
    standing.closed = True
    standing.engagement_status = MatterStanding.ENGAGEMENT_ENDED
    standing.record_version += 1
    standing.updated_at = timezone.now()
    standing.save(update_fields=["closed", "engagement_status", "record_version", "updated_at"])
    record_audit(user, "matter.close", "批准关闭本次委托", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


def _held_catalog(matter: PotentialMatter) -> list[dict]:
    rows = MaterialRecord.objects.filter(matter=matter, state=MaterialRecord.HELD).order_by("id")
    return [{"id": row.id, "original_name": row.original_name, "version_number": row.version_number} for row in rows]


@transaction.atomic
def prepare_archive(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能整理归档", None
    standing = ensure_standing(matter)
    if not standing.closed:
        return 403, "结案后才能整理归档", None
    close = CloseRecord.objects.filter(matter=matter).first()
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    archive = ArchiveRecord.objects.filter(matter=matter, locked=False).order_by("-id").first()
    if archive is not None and payload.get("record_version") != archive.record_version:
        return 409, "归档草稿已变化，请刷新后重新核对", None
    missing = payload.get("missing_items", archive.missing_items if archive else [])
    if not isinstance(missing, list) or any(not isinstance(item, str) for item in missing):
        return 400, "缺件清单格式不正确", None
    summary = _text(payload.get("summary", archive.summary if archive else ""))
    if not summary:
        summary = (
            f"结束原因：{close.end_reason if close else ''}。"
            f"已知结果：{close.known_result if close else ''}。"
            f"履行状态：{standing.performance_status}。"
            f"程序进度：{standing.procedure_status}。"
        )
    if archive is None:
        archive = ArchiveRecord.objects.create(matter=matter)
    archive.catalog = _held_catalog(matter)
    archive.missing_items = [item.strip() for item in missing if item.strip()]
    archive.summary = summary
    archive.end_reason = "" if close is None else close.end_reason
    archive.known_result = "" if close is None else close.known_result
    archive.status = ArchiveRecord.DRAFT
    archive.record_version += 1
    archive.save()
    record_audit(user, "archive.prepare", "整理归档目录", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


@transaction.atomic
def approve_archive(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    if not _is_assignee_lawyer(user, matter):
        return 403, "归档由承办律师批准", None
    if lock_for_write(matter):
        return 200, "", standing_payload(matter, user)
    standing = ensure_standing(matter)
    if not standing.closed:
        return 403, "结案后才能批准归档", None
    archive = ArchiveRecord.objects.select_for_update().filter(matter=matter).order_by("-id").first()
    if archive is None:
        return 400, "请先整理归档目录", None
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != archive.record_version:
        return 409, "记录已更新，请重新核对", None
    if archive.catalog != _held_catalog(matter):
        return 409, "入卷材料已变化，请重新整理目录并核对后再批准", None
    archive.status = ArchiveRecord.APPROVED
    archive.locked = True
    archive.approved_by = user
    archive.approved_at = timezone.now()
    archive.record_version += 1
    archive.save()
    standing.archive_locked = True
    standing.record_version += 1
    standing.updated_at = timezone.now()
    standing.save(update_fields=["archive_locked", "record_version", "updated_at"])
    record_audit(user, "archive.approve", "批准归档并锁定版本", target_type="matter", target_id=matter.id)
    return 200, "", standing_payload(matter, user)


@transaction.atomic
def restart_matter(user, matter_id: int, payload: dict):
    matter, error = _filed_matter(user, matter_id)
    if error is not None:
        return error
    if not _is_assignee_lawyer(user, matter):
        return 403, "重启案件由承办律师办理", None
    PotentialMatter.objects.select_for_update().only("pk").get(pk=matter.pk)
    standing = ensure_standing(matter)
    if not standing.archive_locked:
        return 403, "原卷归档锁定后才能重启", None
    archive = ArchiveRecord.objects.filter(matter=matter, locked=True).order_by("-id").first()
    if archive is None:
        return 403, "原卷归档锁定后才能重启", None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    scope = _text(payload.get("scope"))
    authority = _text(payload.get("instruction_authority"))
    basis = _text(payload.get("authorization_basis"))
    if not scope or not authority or not basis:
        return 400, "重启前须复核委托范围、客户指示权和授权依据", None
    if MatterRestart.objects.filter(previous_matter=matter).exists():
        return 409, "本卷已有重启事项，请刷新核对", None
    created = create_matter(
        user,
        {
            "client_party": matter.client_party,
            "counterparty": matter.counterparty,
            "related_parties": matter.related_parties,
            "matter_type": matter.matter_type,
            "urgent_date": matter.urgent_date.isoformat(),
        },
    )
    status, detail, body = created
    if status != 201 or body is None:
        return status, detail, body
    new_matter = PotentialMatter.objects.get(pk=body["id"])
    MatterRestart.objects.create(
        previous_matter=matter,
        new_matter=new_matter,
        previous_archive=archive,
        scope=scope,
        instruction_authority=authority,
        authorization_basis=basis,
        created_by=user,
    )
    from apps.practice.cards import mark_matter_cards_changed

    mark_matter_cards_changed(matter)
    record_audit(user, "matter.restart", "重启案件并关联旧卷", target_type="matter", target_id=new_matter.id)
    return 201, "", {
        "matter": body,
        "previous_matter_id": matter.id,
        "previous_archive_id": archive.id,
        "scope": scope,
        "instruction_authority": authority,
        "authorization_basis": basis,
        "conflict_recheck": True,
    }


def fulfillment_reminders(matters) -> dict:
    matter_ids = [matter.id for matter in matters]
    pending = []
    unclaimed = []
    for task in WorkTask.objects.filter(
        matter_id__in=matter_ids,
        status=WorkTask.OPEN,
        kind__in=[WorkTask.PERFORMANCE, WorkTask.HANDOVER],
    ).order_by("id"):
        item = {"id": task.id, "title": task.title, "kind": task.kind, "matter_id": task.matter_id}
        if task.kind == WorkTask.HANDOVER:
            unclaimed.append(item)
        else:
            pending.append(item)
    return {"pending": pending, "unclaimed": unclaimed}
