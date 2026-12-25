import hashlib
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.db.models import F, Max, Prefetch

from apps.accounts.audit import record_audit
from apps.accounts.roles import LAWYER
from apps.practice.access import HIDDEN, can_read_material, has_role, matter_for_member
from apps.practice.coverage import describe
from apps.practice.fulfillment import lock_for_write, locked_write_block
from apps.practice.model_access import active_actor
from apps.practice.models import (
    Deadline,
    DeadlineHandling,
    EvidenceLink,
    FactConfirmation,
    FactStatement,
    Issue,
    MaterialRecord,
    ParseJob,
    PotentialMatter,
    WorkTask,
)
from apps.practice.parse import PARSER_VERSION, deadline_task_title

MAX_BYTES = 20 * 1024 * 1024
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,80}$")


def _lock_import(firm_id, request_id, digest):
    # 请求号在全所唯一，原件路径也按律所和摘要共享。仅锁住这两个键，按固定顺序取锁。
    # PostgreSQL 随事务结束释放锁，业务判断仍使用完整请求号、文件摘要和案件编号。
    keys = (f"material-request:{firm_id}:{request_id}", f"material-file:{firm_id}:{digest}")
    locks = {int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], signed=True) for key in keys}
    with connection.cursor() as cursor:
        for key in sorted(locks):
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])


def import_material(user, matter_id: int, upload, request_id: str, supersedes_id: int | None, *,
                    hearing=None, session=None):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未立案不能导入材料", None
    blocked = locked_write_block(matter)
    if blocked is not None:
        return blocked
    if not REQUEST_ID_RE.fullmatch(request_id or ""):
        return 400, "请提供本次导入的请求编号", None
    if upload is None:
        return 400, "请选择要导入的文件", None
    filename = Path(getattr(upload, "name", "") or "").name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".txt", ".pdf"}:
        return 400, "目前只接收 PDF 或纯文本", None
    data = upload.read()
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return 400, "文件是空的", None
    if len(data) > MAX_BYTES:
        return 400, "文件超过可接收的大小", None
    content_type = "application/pdf" if suffix == ".pdf" else "text/plain"
    digest = hashlib.sha256(data).hexdigest()
    with transaction.atomic():
        blocked = lock_for_write(matter)
        if blocked:
            return blocked
        _lock_import(matter.firm_id, request_id, digest)
        # 等待案件锁或共享文件时，案件成员、设备、登录状态和先到的回执都可能改变。
        matter = matter_for_member(user, matter_id)
        if not matter or matter.status != PotentialMatter.FILED or not active_actor(user, session):
            return 404, HIDDEN, None
        previous = None
        if supersedes_id is not None:
            previous = MaterialRecord.objects.select_for_update().filter(
                pk=supersedes_id, matter=matter, firm_id=matter.firm_id, state=MaterialRecord.HELD,
            ).first()
            if previous is None:
                return 404, HIDDEN, None
        existing_request = MaterialRecord.objects.filter(firm_id=matter.firm_id, request_id=request_id).first()
        if existing_request is not None:
            if (existing_request.matter_id != matter.id or existing_request.sha256 != digest
                    or existing_request.previous_id != supersedes_id or existing_request.content_type != content_type):
                return 409, "同一请求不能更换案件、文件类型、内容或修订目标", None
            if hearing is not None:
                if existing_request.state not in {MaterialRecord.PENDING_FILING, MaterialRecord.HELD}:
                    return 404, HIDDEN, None
                if not existing_request.hearing_filings.filter(hearing=hearing).exists():
                    return 409, "请求编号已用于其他来源", None
            elif existing_request.state != MaterialRecord.HELD:
                return 404, HIDDEN, None
            elif existing_request.hearing_filings.exists():
                return 409, "请求编号已用于其他来源", None
            return 200, "", _receipt(existing_request, duplicate=True)
        matches = MaterialRecord.objects.filter(matter=matter, sha256=digest, content_type=content_type)
        if hearing is not None:
            matches = matches.filter(
                hearing_filings__hearing=hearing, state__in=[MaterialRecord.PENDING_FILING, MaterialRecord.HELD],
            )
        else:
            matches = matches.filter(state=MaterialRecord.HELD)
        same_bytes = matches.order_by("id").first()
        if same_bytes is not None and previous is None:
            return 200, "", _receipt(same_bytes, duplicate=True)
        if previous is not None:
            current_child = (
                MaterialRecord.objects.select_for_update()
                .filter(previous=previous, matter=matter, state=MaterialRecord.HELD)
                .order_by("id")
                .first()
            )
            if current_child is not None:
                return 409, "这份材料已经有新版本，请核对后再提交", {
                    "detail": "这份材料已经有新版本，请核对后再提交",
                    "current": _receipt(current_child, duplicate=False),
                }
        stored = _store_bytes(matter.firm_id, digest, data)
        if stored is None:
            return 409, "同一摘要对应了不同内容，已停止写入", None
        material = MaterialRecord.objects.create(
            firm_id=matter.firm_id,
            matter=matter,
            state=MaterialRecord.PENDING_FILING if hearing is not None else MaterialRecord.HELD,
            original_name=filename[:200],
            content_type=content_type,
            sha256=digest,
            byte_size=len(data),
            storage_name=f"materials/{matter.firm_id}/{digest}",
            request_id=request_id,
            version_number=(previous.version_number + 1) if previous is not None else 1,
            previous=previous,
            parse_status=MaterialRecord.PARSE_PENDING,
            created_by=user,
        )
        if hearing is None:
            enqueue_material(material)
        record_audit(user, "material.import", "收到材料", target_type="material", target_id=material.id)
    return 201, "", _receipt(material, duplicate=False)


def enqueue_material(material: MaterialRecord) -> None:
    job, _ = ParseJob.objects.get_or_create(material=material, task_type="parse_pages", parser_version=PARSER_VERSION)
    if job.status == ParseJob.CANCELLED:
        ParseJob.objects.filter(pk=job.pk, status=ParseJob.CANCELLED).update(
            status=ParseJob.PENDING, attempts=0, claimed_at=None, claimed_by="", last_error="",
        )


def _store_bytes(firm_id: int, digest: str, data: bytes) -> str | None:
    relative = f"materials/{firm_id}/{digest}"
    path = Path(settings.PRIVATE_MEDIA_ROOT) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != data:
            return None
        return relative
    temporary = path.with_suffix(".partial")
    temporary.write_bytes(data)
    temporary.replace(path)
    return relative


def read_stored_bytes(material: MaterialRecord) -> bytes | None:
    if not material.storage_name or ".." in material.storage_name or material.storage_name.startswith(("/", "\\")):
        return None
    path = Path(settings.PRIVATE_MEDIA_ROOT) / material.storage_name
    if not path.is_file():
        return None
    return path.read_bytes()


def _receipt(material: MaterialRecord, duplicate: bool) -> dict:
    return {
        "id": material.id,
        "detail": "已收到材料",
        "sha256": material.sha256,
        "original_name": material.original_name,
        "request_id": material.request_id,
        "version_number": material.version_number,
        "duplicate": duplicate,
    }


def list_materials(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    rows = MaterialRecord.objects.filter(matter=matter, state=MaterialRecord.HELD).order_by("id")
    return 200, "", {"results": [_receipt(row, duplicate=False) for row in rows]}


@transaction.atomic
def retry_coverage(user, material):
    blocked = lock_for_write(material.matter)
    if blocked:
        return blocked
    material = MaterialRecord.objects.select_for_update().get(pk=material.pk)
    if not can_read_material(user, material) or material.matter.status != PotentialMatter.FILED:
        return 404, HIDDEN, None
    _, coverage = describe(material)
    if not coverage["can_retry"] or material.parse_jobs.filter(status__in=[ParseJob.RUNNING, ParseJob.PENDING]).exists():
        return 409, "当前没有可补算的缺口，请刷新材料", None
    ParseJob.objects.update_or_create(
        material=material, task_type="parse_pages", parser_version=PARSER_VERSION,
        defaults={"status": ParseJob.PENDING, "attempts": 0, "claimed_by": "", "claimed_at": None, "last_error": ""},
    )
    material.parse_status = MaterialRecord.PARSE_PENDING
    material.save(update_fields=["parse_status"])
    record_audit(user, "material.retry", "补算材料覆盖清单", target_type="material", target_id=material.pk)
    return 202, "", {"detail": "已排队，完成后请重新打开材料核对"}


def material_detail(user, material: MaterialRecord) -> dict:
    pages, coverage = describe(material)
    payload = {
        "id": material.id,
        "marker": material.marker,
        "original_name": material.original_name,
        "content_type": material.content_type,
        "sha256": material.sha256,
        "version_number": material.version_number,
        "parse_status": material.parse_status,
        "pages": pages,
        "coverage": coverage,
    }
    return payload


def list_facts(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    facts = (
        FactStatement.objects.filter(matter=matter)
        .select_related("source_material", "ledger_transaction")
        .prefetch_related("confirmations")
        .order_by(F("occurred_on").asc(nulls_last=True), "sequence", "id")
    )
    return 200, "", {"results": [_fact_payload(fact) for fact in facts]}


@transaction.atomic
def create_fact(user, matter_id: int, payload):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未立案不能记录事实", None
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    body = _text(payload.get("body"))
    if not body:
        return 400, "请填写事实内容", None
    amount = _amount(payload.get("amount"))
    if payload.get("amount") not in (None, "") and amount is None:
        return 400, "金额格式不正确", None
    if amount is not None and amount <= 0:
        return 400, "金额必须大于零", None
    material, page, error = _resolve_source(matter, payload, page_required=False)
    if error is not None:
        return error
    occurred, date_error = _optional_date(payload.get("occurred_on"), "日期格式不正确")
    if date_error is not None:
        return date_error
    sequence, sequence_error = _sequence(matter, payload.get("sequence"))
    if sequence_error is not None:
        return sequence_error
    fact_type = _text(payload.get("fact_type"))
    if fact_type == "client_claim":
        kind, direction = FactStatement.CLIENT_CLAIM, ""
    elif fact_type == "income":
        kind, direction = FactStatement.OBSERVED, "income"
    elif fact_type == "expense":
        kind, direction = FactStatement.OBSERVED, "expense"
    elif fact_type == "other":
        kind, direction = FactStatement.OBSERVED, ""
    else:
        return 400, "请选择事实类型：客户陈述、收入、支出或其他事实", None
    if direction in {"income", "expense"} and amount is None:
        return 400, "收入和支出要填写金额", None
    fact = FactStatement.objects.create(
        matter=matter,
        body=body,
        amount=amount,
        currency=_text(payload.get("currency")) or "CNY",
        kind=kind,
        status=FactStatement.OPEN,
        direction=direction,
        source_material=material,
        source_page=page,
        occurred_on=occurred,
        sequence=sequence,
        created_by=user,
    )
    return 201, "", _fact_payload(fact)


@transaction.atomic
def update_fact(user, fact_id: int, payload):
    fact = FactStatement.objects.select_related("matter", "source_material").filter(pk=fact_id).first()
    if fact is None or matter_for_member(user, fact.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(fact.matter)
    if blocked:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    expected = payload.get("record_version")
    if not isinstance(expected, int):
        return 400, "请带上当前记录版本", None
    body = _text(payload.get("body"))
    if not body:
        return 400, "请填写事实内容", None
    with transaction.atomic():
        current = FactStatement.objects.select_for_update().get(pk=fact.id)
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再保存", {
                "detail": "这份记录已经有新版本，请核对差异后再保存",
                "current": _fact_payload(current),
                "submitted": {"body": body, "record_version": expected},
            }
        if current.origin == "balance":
            return 400, "余额由有效交易计算，不能直接修改", None
        changed = current.body != body
        if changed:
            from apps.practice.provenance import remember

            remember(current, user)
        if current.status == FactStatement.CONFIRMED and changed:
            latest = current.confirmations.order_by("-id").first()
            if latest is None or latest.body != current.body:
                FactConfirmation.objects.get_or_create(
                    fact=current,
                    record_version=current.record_version,
                    defaults={
                        "body": current.body,
                        "amount": current.amount,
                        "currency": current.currency,
                    },
                )
            current.status = FactStatement.OPEN
        current.body = body
        if changed:
            current.record_version += 1
        current.save(update_fields=["body", "record_version", "status"])
        restated = _restate_linked_balances(user, current) if changed else None
        if restated is not None:
            return restated
    current.refresh_from_db()
    return 200, "", _fact_payload(current)


@transaction.atomic
def confirm_fact(user, fact_id: int, payload):
    fact = FactStatement.objects.select_related("matter").filter(pk=fact_id).first()
    if fact is None or matter_for_member(user, fact.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(fact.matter)
    if blocked:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    expected = payload.get("record_version")
    if not isinstance(expected, int):
        return 400, "请带上当前记录版本", None
    source_error = _confirmed_page(fact.source_material, fact.source_page)
    if source_error is not None:
        return source_error
    with transaction.atomic():
        current = FactStatement.objects.select_for_update().get(pk=fact.id)
        source = MaterialRecord.objects.filter(pk=current.source_material_id).first() if current.source_material_id else None
        source_error = _confirmed_page(source, current.source_page)
        if source_error is not None:
            return source_error
        if current.origin == "balance" or current.status == FactStatement.SUPERSEDED:
            return 400, "历史余额只能查阅，不能重新确认", None
        if current.amount is not None and current.amount <= 0:
            return 400, "金额必须大于零", None
        if current.status == FactStatement.PROPOSED:
            return 400, "这是待核对的变更建议，还不能直接确认", None
        if current.record_version != expected:
            saved = FactConfirmation.objects.filter(fact=current, record_version=expected).first()
            if saved is not None and current.status == FactStatement.CONFIRMED and current.body == saved.body:
                return 200, "", _fact_payload(current)
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
                "current": _fact_payload(current),
                "submitted": {"record_version": expected},
            }
        FactConfirmation.objects.get_or_create(
            fact=current,
            record_version=current.record_version,
            defaults={
                "body": current.body,
                "amount": current.amount,
                "currency": current.currency,
                "confirmed_by": user,
            },
        )
        current.status = FactStatement.CONFIRMED
        current.record_version += 1
        current.save(update_fields=["status", "record_version"])
        restated = _restate_linked_balances(user, current)
        if restated is not None:
            return restated
    current.refresh_from_db()
    return 200, "", _fact_payload(current)


@transaction.atomic
def identify_fact(user, fact_id: int, payload):
    fact = FactStatement.objects.select_related("matter").filter(pk=fact_id).first()
    if fact is None or matter_for_member(user, fact.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(fact.matter)
    if blocked:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    expected = payload.get("record_version")
    if not isinstance(expected, int):
        return 400, "请带上当前记录版本", None
    serial = _text(payload.get("serial"))
    with transaction.atomic():
        current = FactStatement.objects.select_for_update().get(pk=fact.id)
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
            }
        if current.origin == "balance":
            return 400, "余额由有效交易计算，不能直接修改", None
        from apps.practice.ledger import assign_serial

        _txn, reason = assign_serial(current, serial)
        if reason == "missing_serial":
            return 400, "请填写核对后的银行流水号", None
        if reason == "not_money":
            return 400, "这笔记录还不能绑定交易", None
        if reason == "bound":
            return 400, "这笔事实已经绑定了另一条流水号", None
        if reason == "conflict":
            return 400, "同一流水号的金额不一致，请先人工核对", None
        if reason == "direction":
            return 400, "同一流水号的收支方向不一致，请先人工核对", None
        if reason == "currency":
            return 400, "币种不同，须先确认汇率和折算依据，不能直接抵扣", None
        if reason == "date":
            return 400, "同一流水号的记账日期不一致，请人工核对", None
        current.record_version += 1
        current.save(update_fields=["record_version"])
        restate = _restate_linked_balances(user, current)
        if restate is not None:
            return restate
    record_audit(user, "fact.identify", "核对了交易身份", target_type="fact", target_id=fact.id)
    current.refresh_from_db()
    return 200, "", _fact_payload(current)


def _restate_linked_balances(user, fact):
    from apps.practice.decisions import _apply_balance, _claim_ids_for_fact

    claim_ids = _claim_ids_for_fact(fact)
    for claim in FactStatement.objects.select_related("matter").filter(pk__in=claim_ids):
        result = _apply_balance(user, claim.matter, claim)
        from apps.practice.decisions import _balance_block

        blocked = _balance_block(result)
        if blocked is not None:
            transaction.set_rollback(True)
            return blocked
    return None


def list_issues(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    issues = _issues_with_evidence(matter)
    return 200, "", {"results": [_issue_payload(issue) for issue in issues]}


@transaction.atomic
def create_issue(user, matter_id: int, payload):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未立案不能记录争点", None
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    title = _text(payload.get("title"))[:200]
    if not title:
        return 400, "请填写争点", None
    if Issue.objects.filter(matter=matter, title=title).exists():
        return 409, "这个争点已经记录过", None
    issue = Issue.objects.create(matter=matter, title=title)
    return 201, "", _issue_payload(issue)


@transaction.atomic
def link_evidence(user, issue_id: int, payload):
    issue = Issue.objects.select_related("matter").filter(pk=issue_id).first()
    if issue is None or matter_for_member(user, issue.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(issue.matter)
    if blocked:
        return blocked
    if issue.matter.status != PotentialMatter.FILED:
        return 403, "未立案不能关联证据", None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    material, page, error = _resolve_source(issue.matter, payload, page_required=True)
    if error is not None:
        return error
    supports = payload.get("supports")
    if not isinstance(supports, bool):
        return 400, "请标明这份材料是否支持该争点", None
    scope = _text(payload.get("support_scope"))
    if scope not in {EvidenceLink.DELIVERY, EvidenceLink.QUALITY, EvidenceLink.PAYMENT, "other"}:
        return 400, "请选择证据对应的范围", None
    limitation = _text(payload.get("limitation"))
    page_ready = material.pages.filter(page_number=page).exists()
    _link, created = EvidenceLink.objects.get_or_create(
        issue=issue,
        material=material,
        page_number=page,
        support_scope=scope,
        defaults={
            "supports": supports,
            "limitation": limitation,
            "status": EvidenceLink.RECORDED if page_ready else EvidenceLink.PROPOSED,
        },
    )
    if not created:
        return 409, "这条证据关联已经记录过", {"detail": "这条证据关联已经记录过"}
    return 201, "", _issue_payload(_fresh_issue(issue.id))


@transaction.atomic
def confirm_evidence(user, link_id: int, payload):
    link, error = _evidence_for_member(user, link_id)
    if error is not None:
        return error
    blocked = lock_for_write(link.issue.matter)
    if blocked:
        return blocked
    expected, version_error = _expected_version(payload)
    if version_error is not None:
        return version_error
    source_error = _confirmed_page(link.material, link.page_number)
    if source_error is not None:
        return source_error
    with transaction.atomic():
        current = EvidenceLink.objects.select_for_update().get(pk=link.id)
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
            }
        material = MaterialRecord.objects.filter(pk=current.material_id).first()
        source_error = _confirmed_page(material, current.page_number)
        if source_error is not None:
            return source_error
        if current.status != EvidenceLink.RECORDED:
            current.status = EvidenceLink.RECORDED
            current.record_version += 1
            current.save(update_fields=["status", "record_version"])
    return 200, "", _issue_payload(_fresh_issue(link.issue_id))


@transaction.atomic
def update_evidence(user, link_id: int, payload):
    link, error = _evidence_for_member(user, link_id)
    if error is not None:
        return error
    blocked = lock_for_write(link.issue.matter)
    if blocked:
        return blocked
    expected, version_error = _expected_version(payload)
    if version_error is not None:
        return version_error
    material = link.material
    page = link.page_number
    supports = link.supports
    scope = link.support_scope
    limitation = link.limitation
    if "source_material_id" in payload or "material_id" in payload:
        raw_id = payload.get("source_material_id", payload.get("material_id"))
        material_id = _positive_int(raw_id)
        material = (
            MaterialRecord.objects.filter(
                pk=material_id,
                matter_id=link.issue.matter_id,
                state=MaterialRecord.HELD,
            ).first()
            if material_id is not None
            else None
        )
        if material is None:
            return 404, HIDDEN, None
    if "source_page" in payload or "page_number" in payload:
        raw_page = payload.get("source_page", payload.get("page_number"))
        page = _positive_int(raw_page)
        if page is None:
            return 400, "页码不正确", None
    page_error = _existing_page(material, page)
    if page_error is not None:
        return page_error
    if "supports" in payload:
        if not isinstance(payload.get("supports"), bool):
            return 400, "请标明这份材料是否支持该争点", None
        supports = payload["supports"]
    if "support_scope" in payload:
        scope = _text(payload.get("support_scope"))
        if scope not in {EvidenceLink.DELIVERY, EvidenceLink.QUALITY, EvidenceLink.PAYMENT, "other"}:
            return 400, "请选择证据对应的范围", None
    if "limitation" in payload:
        limitation = _text(payload.get("limitation"))
    changed = (
        material.id != link.material_id
        or page != link.page_number
        or supports != link.supports
        or scope != link.support_scope
        or limitation != link.limitation
    )
    with transaction.atomic():
        current = EvidenceLink.objects.select_for_update().get(pk=link.id)
        if current.record_version != expected:
            fresh = EvidenceLink.objects.select_related("material").get(pk=current.pk)
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
                "current": _evidence_payload(fresh),
                "submitted": {"record_version": expected},
            }
        if not changed:
            return 200, "", _issue_payload(_fresh_issue(current.issue_id))
        taken = EvidenceLink.objects.filter(
            issue_id=current.issue_id,
            material_id=material.id,
            page_number=page,
            support_scope=scope,
        ).exclude(pk=current.id)
        if taken.exists():
            return 409, "这条证据关联已经记录过", {"detail": "这条证据关联已经记录过"}
        current.material = material
        current.page_number = page
        current.supports = supports
        current.support_scope = scope
        current.limitation = limitation
        current.status = EvidenceLink.PROPOSED
        current.record_version += 1
        current.save()
    return 200, "", _issue_payload(_fresh_issue(link.issue_id))


@transaction.atomic
def unlink_evidence(user, link_id: int, payload):
    link, error = _evidence_for_member(user, link_id)
    if error is not None:
        return error
    blocked = lock_for_write(link.issue.matter)
    if blocked:
        return blocked
    expected, version_error = _expected_version(payload)
    if version_error is not None:
        return version_error
    with transaction.atomic():
        current = EvidenceLink.objects.select_for_update().get(pk=link.id)
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
            }
        issue_id = current.issue_id
        current.delete()
    return 200, "", _issue_payload(_fresh_issue(issue_id))


def list_deadlines(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    rows = matter.deadlines.select_related("source_material").prefetch_related("tasks", "handlings").order_by("id")
    return 200, "", {
        "results": [_deadline_payload(row) for row in rows],
        "can_confirm": _is_responsible_lawyer(user, matter),
    }


@transaction.atomic
def create_deadline(user, matter_id: int, payload):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未立案不能登记期限", None
    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    trigger = _text(payload.get("trigger_event"))
    timezone_name = _text(payload.get("original_timezone")) or "Asia/Shanghai"
    if not trigger:
        return 400, "请填写触发事件", None
    material, page, error = _resolve_source(matter, payload, page_required=False)
    if error is not None:
        return error
    start_known = payload.get("start_known") is True
    due = None
    if start_known:
        if not _is_responsible_lawyer(user, matter):
            return 403, "关键期限由承办律师确认", None
        due, date_error = _optional_date(payload.get("official_due_date"), "截止日期格式不正确")
        if date_error is not None or due is None:
            return date_error or (400, "起算点已明确时请填写截止日期", None)
        source_error = _confirmed_page(material, page)
        if source_error is not None:
            return source_error
    trigger = trigger[:200]
    defaults = {
        "original_timezone": timezone_name[:64],
        "official_due_date": due if start_known else None,
        "verification_status": Deadline.VERIFIED if start_known else Deadline.UNVERIFIED,
    }
    if material is None:
        deadline = Deadline.objects.create(matter=matter, trigger_event=trigger, source_page=page, **defaults)
        created = True
    else:
        deadline, created = Deadline.objects.get_or_create(
            matter=matter,
            source_material=material,
            source_page=page,
            trigger_event=trigger,
            defaults=defaults,
        )
    if not created and deadline.verification_status == Deadline.WITHDRAWN:
        return 409, "这条期限已经撤销", {"detail": "这条期限已经撤销"}
    if created and not start_known:
        WorkTask.objects.create(
            matter=matter,
            title=deadline_task_title(deadline),
            kind=WorkTask.VERIFY,
            deadline=deadline,
        )
    return (201 if created else 200), "", _deadline_payload(deadline)


@transaction.atomic
def verify_deadline(user, deadline_id: int, payload):
    deadline = Deadline.objects.select_related("matter").filter(pk=deadline_id).first()
    if deadline is None or matter_for_member(user, deadline.matter_id) is None:
        return 404, HIDDEN, None
    blocked = lock_for_write(deadline.matter)
    if blocked:
        return blocked
    if deadline.verification_status == Deadline.WITHDRAWN:
        return 400, "这条期限已经撤销", None
    if not _is_responsible_lawyer(user, deadline.matter):
        return 403, "关键期限由承办律师确认", None
    source_error = _confirmed_page(deadline.source_material, deadline.source_page)
    if source_error is not None:
        return source_error
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    expected = payload.get("record_version")
    if not isinstance(expected, int):
        return 400, "请带上当前记录版本", None
    if payload.get("start_known") is not True:
        return 400, "起算点仍不清楚，不能确认期限", None
    due, date_error = _optional_date(payload.get("official_due_date"), "截止日期格式不正确")
    if date_error is not None or due is None:
        return date_error or (400, "起算点已明确时请填写截止日期", None)
    with transaction.atomic():
        current = Deadline.objects.select_for_update().get(pk=deadline.id)
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
                "current": _deadline_payload(current),
                "submitted": {"record_version": expected},
            }
        current.official_due_date = due
        current.verification_status = Deadline.VERIFIED
        current.record_version += 1
        current.save(update_fields=["official_due_date", "verification_status", "record_version"])
        current.tasks.filter(kind=WorkTask.VERIFY, status=WorkTask.OPEN).update(status=WorkTask.DONE)
    current.refresh_from_db()
    return 200, "", _deadline_payload(current)


@transaction.atomic
def update_deadline(user, deadline_id: int, payload):
    deadline, error = _open_deadline(user, deadline_id)
    if error is not None:
        return error
    blocked = lock_for_write(deadline.matter)
    if blocked:
        return blocked
    expected, version_error = _expected_version(payload)
    if version_error is not None:
        return version_error
    if deadline.verification_status == Deadline.VERIFIED:
        return 400, "已确认的期限不能修改来源", None
    if deadline.verification_status == Deadline.WITHDRAWN:
        return 400, "这条期限已经撤销", None
    material = deadline.source_material
    page = deadline.source_page
    trigger = deadline.trigger_event
    if "source_material_id" in payload or "material_id" in payload:
        raw_id = payload.get("source_material_id", payload.get("material_id"))
        if raw_id in (None, ""):
            material = None
        else:
            material_id = _positive_int(raw_id)
            material = (
                MaterialRecord.objects.filter(pk=material_id, matter_id=deadline.matter_id, state=MaterialRecord.HELD).first()
                if material_id is not None
                else None
            )
            if material is None:
                return 404, HIDDEN, None
    if "source_page" in payload or "page_number" in payload:
        raw_page = payload.get("source_page", payload.get("page_number"))
        if raw_page in (None, ""):
            page = None
        else:
            page = _positive_int(raw_page)
            if page is None:
                return 400, "页码不正确", None
    if material is not None and page is not None:
        page_error = _existing_page(material, page)
        if page_error is not None:
            return page_error
    if "trigger_event" in payload:
        trigger = _text(payload.get("trigger_event"))[:200]
        if not trigger:
            return 400, "请填写触发事件", None
    changed = material != deadline.source_material or page != deadline.source_page or trigger != deadline.trigger_event
    summary = _deadline_change_summary(deadline, material, page, trigger)
    with transaction.atomic():
        current = Deadline.objects.select_for_update().get(pk=deadline.id)
        if current.verification_status != Deadline.UNVERIFIED:
            return 400, "已确认的期限不能修改来源", None
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
            }
        if not changed:
            return 200, "", _deadline_payload(current)
        clash = Deadline.objects.filter(
            matter_id=current.matter_id,
            source_material=material,
            source_page=page,
            trigger_event=trigger,
        ).exclude(pk=current.id)
        if clash.exists():
            return 409, "这条期限已经登记过", {"detail": "这条期限已经登记过"}
        current.source_material = material
        current.source_page = page
        current.trigger_event = trigger
        current.record_version += 1
        current.save(update_fields=["source_material", "source_page", "trigger_event", "record_version"])
        current.tasks.filter(kind=WorkTask.VERIFY, status=WorkTask.OPEN).update(title=deadline_task_title(current))
        DeadlineHandling.objects.create(deadline=current, action=DeadlineHandling.CORRECTED, summary=summary)
    record_audit(user, "deadline.correct", "修正待核期限", target_type="deadline", target_id=deadline.id)
    saved = Deadline.objects.select_related("source_material").prefetch_related("tasks", "handlings").get(pk=deadline.id)
    return 200, "", _deadline_payload(saved)


@transaction.atomic
def withdraw_deadline(user, deadline_id: int, payload):
    deadline, error = _open_deadline(user, deadline_id)
    if error is not None:
        return error
    blocked = lock_for_write(deadline.matter)
    if blocked:
        return blocked
    expected, version_error = _expected_version(payload)
    if version_error is not None:
        return version_error
    if deadline.verification_status == Deadline.VERIFIED:
        return 400, "已确认的期限不能撤销", None
    if deadline.verification_status == Deadline.WITHDRAWN:
        return 400, "这条期限已经撤销", None
    with transaction.atomic():
        current = Deadline.objects.select_for_update().get(pk=deadline.id)
        if current.verification_status == Deadline.VERIFIED:
            return 400, "已确认的期限不能撤销", None
        if current.verification_status == Deadline.WITHDRAWN:
            return 400, "这条期限已经撤销", None
        if current.record_version != expected:
            return 409, "这份记录已经有新版本，请核对差异后再确认", {
                "detail": "这份记录已经有新版本，请核对差异后再确认",
            }
        current.verification_status = Deadline.WITHDRAWN
        current.record_version += 1
        current.save(update_fields=["verification_status", "record_version"])
        current.tasks.filter(kind=WorkTask.VERIFY, status=WorkTask.OPEN).update(status=WorkTask.DONE)
        DeadlineHandling.objects.create(
            deadline=current,
            action=DeadlineHandling.WITHDRAWN,
            summary="已撤销待核期限",
        )
    record_audit(user, "deadline.withdraw", "撤销待核期限", target_type="deadline", target_id=deadline.id)
    saved = Deadline.objects.select_related("source_material").prefetch_related("tasks", "handlings").get(pk=deadline.id)
    return 200, "", _deadline_payload(saved)


def _open_deadline(user, deadline_id: int):
    deadline = Deadline.objects.select_related("matter", "source_material").filter(pk=deadline_id).first()
    if deadline is None or matter_for_member(user, deadline.matter_id) is None:
        return None, (404, HIDDEN, None)
    if deadline.matter.status != PotentialMatter.FILED:
        return None, (403, "未立案不能登记期限", None)
    return deadline, None


def _deadline_change_summary(deadline: Deadline, material, page, trigger: str) -> str:
    parts = []
    old_page = deadline.source_page or 0
    new_page = page or 0
    if page != deadline.source_page:
        parts.append(f"来源页由第 {old_page} 页改为第 {new_page} 页")
    if material != deadline.source_material:
        parts.append("已更换来源材料")
    if trigger != deadline.trigger_event:
        parts.append("已修正触发事件")
    return "；".join(parts)[:200] or "已修正待核期限"


def _deadline_payload(deadline: Deadline) -> dict:
    task = deadline.tasks.filter(kind=WorkTask.VERIFY).order_by("id").first()
    material = deadline.source_material if deadline.source_material_id else None
    return {
        "id": deadline.id,
        "trigger_event": deadline.trigger_event,
        "original_timezone": deadline.original_timezone,
        "official_due_date": deadline.official_due_date.isoformat() if deadline.official_due_date else None,
        "verification_status": deadline.verification_status,
        "source_material_id": deadline.source_material_id,
        "source_name": material.original_name if material is not None else "",
        "source_version": material.version_number if material is not None else None,
        "source_page": deadline.source_page,
        "record_version": deadline.record_version,
        "task_id": task.id if task else None,
        "task_status": task.status if task else None,
        "handlings": [
            {"action": item.action, "summary": item.summary, "created_at": item.created_at.isoformat()}
            for item in deadline.handlings.all()
        ],
    }


def _fact_payload(fact: FactStatement) -> dict:
    page_text = ""
    if fact.source_material_id and fact.source_page:
        page = fact.source_material.pages.filter(page_number=fact.source_page).first()
        if page is not None:
            page_text = page.text
    return {
        "id": fact.id,
        "body": fact.body,
        "amount": _decimal(fact.amount),
        "currency": fact.currency,
        "kind": fact.kind,
        "status": fact.status,
        "attribution": fact.attribution,
        "direction": fact.direction,
        "origin": fact.origin,
        "serial": fact.ledger_transaction.serial if fact.ledger_transaction_id else "",
        "source_material_id": fact.source_material_id,
        "source_page": fact.source_page,
        "occurred_on": fact.occurred_on.isoformat() if fact.occurred_on else None,
        "sequence": fact.sequence,
        "page_text": page_text,
        "record_version": fact.record_version,
        "confirmations": [
            {
                "record_version": item.record_version,
                "body": item.body,
                "confirmed_at": item.confirmed_at.isoformat(),
            }
            for item in fact.confirmations.all().order_by("id")
        ],
    }


def _issue_payload(issue: Issue) -> dict:
    return {
        "id": issue.id,
        "title": issue.title,
        "record_version": issue.record_version,
        "evidence": [_evidence_payload(link) for link in issue.evidence_links.all().order_by("id")],
    }


def _evidence_payload(link: EvidenceLink) -> dict:
    material = link.material
    return {
        "id": link.id,
        "material_id": link.material_id,
        "original_name": material.original_name,
        "version_number": material.version_number,
        "page_number": link.page_number,
        "supports": link.supports,
        "support_scope": link.support_scope,
        "limitation": link.limitation,
        "status": link.status,
        "record_version": link.record_version,
    }


def _issues_with_evidence(matter):
    return matter.issues.prefetch_related(
        Prefetch(
            "evidence_links",
            queryset=EvidenceLink.objects.select_related("material").order_by("id"),
        )
    ).order_by("id")


def _fresh_issue(issue_id: int) -> Issue:
    return Issue.objects.prefetch_related(
        Prefetch(
            "evidence_links",
            queryset=EvidenceLink.objects.select_related("material").order_by("id"),
        )
    ).get(pk=issue_id)


def _evidence_for_member(user, link_id: int):
    link = EvidenceLink.objects.select_related("issue", "issue__matter", "material").filter(pk=link_id).first()
    if link is None or matter_for_member(user, link.issue.matter_id) is None:
        return None, (404, HIDDEN, None)
    if link.issue.matter.status != PotentialMatter.FILED:
        return None, (403, "未立案不能关联证据", None)
    return link, None


def _expected_version(payload):
    if not isinstance(payload, dict):
        return None, (400, "请求格式不正确", None)
    expected = payload.get("record_version")
    if not isinstance(expected, int):
        return None, (400, "请带上当前记录版本", None)
    return expected, None


def _resolve_source(matter, payload, *, page_required: bool):
    raw_id = payload.get("source_material_id", payload.get("material_id"))
    raw_page = payload.get("source_page", payload.get("page_number"))
    if raw_id in (None, "") and raw_page in (None, ""):
        if page_required:
            return None, None, (400, "请选择本案已入库的材料", None)
        return None, None, None
    if raw_id in (None, ""):
        return None, None, (400, "请选择来源材料", None)
    material_id = _positive_int(raw_id)
    material = (
        MaterialRecord.objects.filter(pk=material_id, matter=matter, state=MaterialRecord.HELD).first()
        if material_id is not None
        else None
    )
    if material is None:
        return None, None, (404, HIDDEN, None)
    if raw_page in (None, ""):
        if page_required:
            return None, None, (400, "请填写来源页码", None)
        return material, None, None
    page = _positive_int(raw_page)
    if page is None:
        return None, None, (400, "页码不正确", None)
    page_error = _existing_page(material, page)
    if page_error is not None:
        return None, None, page_error
    return material, page, None


def _existing_page(material, page: int):
    known = list(material.pages.values_list("page_number", flat=True))
    if not known and material.parse_status in {"", MaterialRecord.PARSE_PENDING}:
        return None
    if page not in known:
        return (400, "这份材料没有这一页", None)
    return None


def _confirmed_page(material, page):
    if material is None or page is None:
        return None
    known = list(material.pages.values_list("page_number", flat=True))
    if page in known:
        return None
    if not known and material.parse_status in {"", MaterialRecord.PARSE_PENDING}:
        return (400, "来源页还没有解析完成，不能确认", None)
    return (400, "这份材料没有这一页，不能确认", None)


def _is_responsible_lawyer(user, matter) -> bool:
    return bool(user) and has_role(user, LAWYER) and matter.assignee_id == user.id


def _optional_date(value, message: str):
    if value in (None, ""):
        return None, None
    if not isinstance(value, str):
        return None, (400, message, None)
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, (400, message, None)


def _sequence(matter, value):
    if value in (None, ""):
        current = FactStatement.objects.filter(matter=matter).aggregate(Max("sequence"))["sequence__max"] or 0
        return current + 1, None
    number = _positive_int(value)
    if number is None:
        return None, (400, "顺序号不正确", None)
    return number, None


def _positive_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    return None


def _decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _amount(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()
