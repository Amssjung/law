import datetime
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.accounts.models import TeamMembership, User
from apps.accounts.roles import ASSISTANT, LAWYER, OTHER_LAWYER, REVIEWER
from apps.practice.conflict import screen_conflicts
from apps.practice.models import (
    AuthorizationScope,
    CaseMember,
    ConflictHit,
    Deadline,
    MaterialRecord,
    PotentialMatter,
    ReviewEvent,
    WorkTask,
)

HIDDEN = "没有可查看的记录"
CASE_PURPOSE = "办案"
INTAKE_FIELDS = {"client_party", "counterparty", "related_parties", "matter_type", "urgent_date"}
DEVICE_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{8,80}$")
OPEN_STATUSES = {PotentialMatter.CONFLICT_PENDING, PotentialMatter.CLEARED, PotentialMatter.FILED}
SNAPSHOT_FIELDS = ("scope", "instruction_authority", "authorization_basis")


def is_team_member(user, matter: PotentialMatter) -> bool:
    if user is None or matter is None:
        return False
    return TeamMembership.objects.filter(team_id=matter.team_id, user=user).exists()


def has_role(user, role: str) -> bool:
    return user.groups.filter(name=role).exists()


def is_lawyer(user) -> bool:
    return has_role(user, LAWYER) or has_role(user, OTHER_LAWYER)


def _has_case_grant(user, matter: PotentialMatter) -> bool:
    is_member = CaseMember.objects.filter(matter=matter, user=user).exists()
    has_scope = AuthorizationScope.objects.filter(
        matter=matter,
        user=user,
        purpose=CASE_PURPOSE,
        revoked_at__isnull=True,
    ).exists()
    return is_member and has_scope


def can_view_matter(user, matter: PotentialMatter | None) -> bool:
    if user is None or matter is None or not getattr(user, "is_authenticated", False):
        return False
    if user.firm_id != matter.firm_id:
        return False
    if matter.status == PotentialMatter.FILED:
        return _has_case_grant(user, matter)
    return is_team_member(user, matter)


def visible_matters(user):
    team_ids = TeamMembership.objects.filter(user=user).values("team_id")
    member_ids = CaseMember.objects.filter(user=user).values("matter_id")
    scope_ids = AuthorizationScope.objects.filter(
        user=user,
        purpose=CASE_PURPOSE,
        revoked_at__isnull=True,
    ).values("matter_id")
    filed_grant = Q(status=PotentialMatter.FILED) & Q(pk__in=member_ids) & Q(pk__in=scope_ids)
    team_intake = Q(team_id__in=team_ids) & ~Q(status=PotentialMatter.FILED)
    return (
        PotentialMatter.objects.filter(firm_id=user.firm_id)
        .filter(filed_grant | team_intake)
        .select_related("team", "assignee")
        .prefetch_related("conflict_hits")
        .distinct()
    )


def single_team(user):
    memberships = list(TeamMembership.objects.filter(user=user).select_related("team"))
    if len(memberships) != 1:
        return None
    return memberships[0].team


def can_read_material(user, material: MaterialRecord) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if material.state != MaterialRecord.HELD or material.matter_id is None:
        return False
    if material.firm_id != getattr(user, "firm_id", None):
        return False
    return can_view_matter(user, material.matter)


def read_material_for_worker(material: MaterialRecord):
    """Only a held original on a filed matter can be parsed. Revoked and unassigned stay closed."""
    if material is None or material.state != MaterialRecord.HELD or material.matter_id is None:
        return None
    if material.matter.status != PotentialMatter.FILED or not material.storage_name:
        return None
    return material


def matter_for_member(user, matter_id: int) -> PotentialMatter | None:
    matter = (
        PotentialMatter.objects.filter(pk=matter_id).select_related("team", "firm", "assignee").first()
    )
    if not can_view_matter(user, matter):
        return None
    return matter


def _hit_payload(hit: ConflictHit) -> dict:
    return {
        "id": hit.id,
        "status": hit.status,
        "reason": hit.reason,
        "matched_name": hit.matched_name,
        "matched_role": hit.matched_role,
        "source_role": hit.source_role,
        "scope": hit.scope,
    }


def _candidate_lawyers(matter: PotentialMatter, viewer=None) -> list[dict]:
    lawyers = (
        User.objects.filter(
            firm_id=matter.firm_id,
            memberships__team_id=matter.team_id,
            is_active=True,
            groups__name__in=(LAWYER, OTHER_LAWYER),
        )
        .distinct()
        .order_by("id")
    )
    if viewer is not None:
        lawyers = lawyers.exclude(pk=viewer.id)
    return [{"id": lawyer.id, "display_name": lawyer.display_name or lawyer.username} for lawyer in lawyers]


def public_matter(matter: PotentialMatter, viewer=None) -> dict:
    assignee_name = ""
    if matter.assignee_id is not None:
        assignee = matter.assignee
        assignee_name = assignee.display_name or assignee.username
    payload = {
        "id": matter.id,
        "status": matter.status,
        "client_party": matter.client_party,
        "counterparty": matter.counterparty,
        "related_parties": matter.related_parties,
        "matter_type": matter.matter_type,
        "urgent_date": matter.urgent_date.isoformat(),
        "team": matter.team.name,
        "assignee_id": matter.assignee_id,
        "assignee_name": assignee_name,
        "conflict_hits": [_hit_payload(hit) for hit in matter.conflict_hits.all().order_by("id")],
    }
    if matter.status in {PotentialMatter.CLEARED, PotentialMatter.FILED}:
        payload["interview_notes"] = matter.interview_notes
        payload["scope"] = matter.scope
        payload["instruction_authority"] = matter.instruction_authority
        payload["authorization_basis"] = matter.authorization_basis
    if matter.status == PotentialMatter.CLEARED:
        payload["candidate_lawyers"] = _candidate_lawyers(matter, viewer)
    return payload


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _snapshot(matter: PotentialMatter) -> dict:
    return {field: getattr(matter, field) for field in SNAPSHOT_FIELDS}


def _snapshot_ready(snapshot) -> bool:
    if not isinstance(snapshot, dict):
        return False
    return all(_text(snapshot.get(field)) for field in SNAPSHOT_FIELDS)


def _snapshot_matches(snapshot, matter: PotentialMatter) -> bool:
    if not isinstance(snapshot, dict):
        return False
    return all(_text(snapshot.get(field)) == _text(getattr(matter, field)) for field in SNAPSHOT_FIELDS)


def _retire_file_review(review: ReviewEvent, reason: str) -> None:
    review.status = ReviewEvent.RETURNED
    review.return_reason = reason
    review.decided_at = timezone.now()
    review.save(update_fields=["status", "return_reason", "decided_at"])


def _pending_file_review(matter: PotentialMatter) -> ReviewEvent | None:
    return (
        ReviewEvent.objects.filter(matter=matter, kind=ReviewEvent.FILE_CASE, status=ReviewEvent.PENDING)
        .select_related("matter", "responsible_lawyer")
        .first()
    )


def create_matter(user, payload) -> tuple[int, str, dict | None]:
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    if set(payload) - INTAKE_FIELDS:
        return 400, "冲突放行前只接受必要主体和紧急日期", None
    client_party = _text(payload.get("client_party"))
    counterparty = _text(payload.get("counterparty"))
    matter_type = _text(payload.get("matter_type"))
    if not client_party or not counterparty or not matter_type:
        return 400, "请填写必要主体和事项类型", None
    try:
        urgent_date = datetime.date.fromisoformat(_text(payload.get("urgent_date")))
    except ValueError:
        return 400, "请填写紧急日期", None
    team = single_team(user)
    if team is None or team.firm_id != user.firm_id:
        return 403, "当前身份不能接谈", None
    with transaction.atomic():
        matter = PotentialMatter.objects.create(
            firm_id=user.firm_id,
            team=team,
            created_by=user,
            client_party=client_party,
            counterparty=counterparty,
            related_parties=_text(payload.get("related_parties")),
            matter_type=matter_type,
            urgent_date=urgent_date,
        )
        screen_conflicts(matter)
        ReviewEvent.objects.create(
            firm_id=user.firm_id,
            matter=matter,
            kind=ReviewEvent.CONFLICT,
            requested_by=user,
            summary="冲突初筛",
        )
    matter = PotentialMatter.objects.select_related("team", "assignee").get(pk=matter.pk)
    return 201, "", public_matter(matter, user)


def save_interview(user, matter_id: int, notes: str) -> tuple[int, str, dict | None]:
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status not in {PotentialMatter.CLEARED, PotentialMatter.FILED}:
        return 403, "冲突未放行，不能深入访谈", None
    cleaned = _text(notes)
    if not cleaned:
        return 400, "请填写访谈内容", None
    matter.interview_notes = cleaned
    matter.save(update_fields=["interview_notes", "updated_at"])
    return 200, "", public_matter(matter, user)


def save_engagement(user, matter_id: int, payload) -> tuple[int, str, dict | None]:
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.CLEARED:
        return 403, "冲突未放行，不能确认委托", None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    scope = _text(payload.get("scope"))
    authority = _text(payload.get("instruction_authority"))
    basis = _text(payload.get("authorization_basis"))
    if not scope or not authority or not basis:
        return 400, "请填写委托范围、客户指示权和授权依据", None
    if _pending_file_review(matter) is not None:
        return 403, "立案申请待审，不能修改委托内容。退回或撤回后才能修改并重新提交。", None
    matter.scope = scope
    matter.instruction_authority = authority
    matter.authorization_basis = basis
    matter.save(update_fields=["scope", "instruction_authority", "authorization_basis", "updated_at"])
    return 200, "", public_matter(matter, user)


def _engagement_ready(matter: PotentialMatter) -> bool:
    return bool(matter.scope.strip() and matter.instruction_authority.strip() and matter.authorization_basis.strip())


def _grant_case(matter: PotentialMatter, person, role_name: str) -> None:
    CaseMember.objects.get_or_create(matter=matter, user=person, defaults={"role_name": role_name})
    scope, _created = AuthorizationScope.objects.get_or_create(
        matter=matter,
        user=person,
        purpose=CASE_PURPOSE,
    )
    if scope.revoked_at is not None:
        scope.revoked_at = None
        scope.save(update_fields=["revoked_at"])


def _open_case(matter: PotentialMatter, responsible, requester, snapshot: dict) -> None:
    matter.status = PotentialMatter.FILED
    matter.filed_at = timezone.now()
    matter.assignee = responsible
    matter.scope = _text(snapshot.get("scope"))
    matter.instruction_authority = _text(snapshot.get("instruction_authority"))
    matter.authorization_basis = _text(snapshot.get("authorization_basis"))
    matter.save(
        update_fields=[
            "status",
            "filed_at",
            "assignee",
            "scope",
            "instruction_authority",
            "authorization_basis",
            "updated_at",
        ]
    )
    _grant_case(matter, responsible, LAWYER)
    if (requester.id != responsible.id and requester.is_active and requester.firm_id == matter.firm_id
            and is_team_member(requester, matter) and (has_role(requester, ASSISTANT) or is_lawyer(requester))):
        role_name = ASSISTANT if has_role(requester, ASSISTANT) else (LAWYER if has_role(requester, LAWYER) else OTHER_LAWYER)
        _grant_case(matter, requester, role_name)


def _responsible_lawyer(matter: PotentialMatter, lawyer_id: int | None):
    if lawyer_id is None:
        return None
    lawyer = User.objects.filter(pk=lawyer_id, firm_id=matter.firm_id, is_active=True).first()
    if lawyer is None or not is_lawyer(lawyer) or not is_team_member(lawyer, matter):
        return None
    return lawyer


def file_matter(user, matter_id: int, responsible_lawyer_id: int | None) -> tuple[int, str, dict | None]:
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status == PotentialMatter.FILED:
        return 400, "已经立案", None
    if matter.status != PotentialMatter.CLEARED:
        return 403, "冲突未放行，不能立案", None
    if not _engagement_ready(matter):
        return 403, "委托范围、客户指示权和授权依据确认后才能立案", None
    if not (has_role(user, ASSISTANT) or is_lawyer(user)):
        return 403, "当前身份不能立案", None
    lawyer = _responsible_lawyer(matter, responsible_lawyer_id)
    if lawyer is None:
        return 400, "请指定承办律师", None
    if lawyer.id == user.id:
        return 400, "不能把自己指定为承办律师。请选择其他承办律师确认立案。", None
    pending = _pending_file_review(matter)
    if (
        pending is not None
        and pending.requested_by_id == user.id
        and pending.responsible_lawyer_id == lawyer.id
        and _snapshot_matches(pending.engagement_snapshot, matter)
    ):
        payload = review_payload(pending, user)
        payload["detail"] = "已提交立案申请"
        return 200, "", payload
    with transaction.atomic():
        if pending is not None:
            if not _snapshot_matches(pending.engagement_snapshot, matter):
                reason = "委托内容已变化，原申请失效"
            elif pending.responsible_lawyer_id != lawyer.id:
                reason = "承办律师已变更，原申请失效"
            else:
                reason = "立案申请已重新提交，原申请失效"
            _retire_file_review(pending, reason)
            returned = pending
        else:
            returned = (
                ReviewEvent.objects.filter(matter=matter, kind=ReviewEvent.FILE_CASE, status=ReviewEvent.RETURNED)
                .order_by("-id")
                .first()
            )
        review = ReviewEvent.objects.create(
            firm_id=matter.firm_id,
            matter=matter,
            kind=ReviewEvent.FILE_CASE,
            requested_by=user,
            summary="立案申请",
            responsible_lawyer=lawyer,
            engagement_snapshot=_snapshot(matter),
            resubmitted_from=returned,
        )
        record_audit(user, "review.file_case.submit", "提交立案申请", target_type="review", target_id=review.id)
    review = ReviewEvent.objects.select_related("matter", "responsible_lawyer").get(pk=review.pk)
    payload = review_payload(review, user)
    payload["detail"] = "已提交立案申请"
    return 200, "", payload


def analogous_cases(user, matter_id: int, payload=None) -> tuple[int, str, dict | None]:
    from apps.practice.cards import search_analogous

    return search_analogous(user, matter_id, payload if isinstance(payload, dict) else {})


def visible_reviews(user):
    # 历史申请中的身份不能替代当前阅卷权。冲突审核人仍可处理本所跨团队接谈。
    query = (Q(requested_by=user) | Q(responsible_lawyer=user)) & Q(matter_id__in=visible_matters(user).values("pk"))
    if has_role(user, REVIEWER) and user.firm_id is not None:
        query |= Q(kind=ReviewEvent.CONFLICT) & ~Q(matter__status=PotentialMatter.FILED)
    return ReviewEvent.objects.filter(query, firm_id=user.firm_id).select_related("matter", "responsible_lawyer").distinct()


def review_payload(review: ReviewEvent, user) -> dict:
    matter = review.matter
    lawyer = review.responsible_lawyer
    is_responsible = review.kind == ReviewEvent.FILE_CASE and review.responsible_lawyer_id == user.id and is_lawyer(user)
    can_decide = review.status == ReviewEvent.PENDING and review.requested_by_id != user.id and (
        (review.kind == ReviewEvent.CONFLICT and has_role(user, REVIEWER)) or is_responsible
    )
    can_withdraw = (
        review.kind == ReviewEvent.FILE_CASE
        and review.status == ReviewEvent.PENDING
        and review.requested_by_id == user.id
    )
    if is_responsible:
        decision_label = "确认立案"
    elif review.kind == ReviewEvent.CONFLICT:
        decision_label = "放行"
    else:
        decision_label = "批准"
    return {
        "id": review.id,
        "kind": review.kind,
        "status": review.status,
        "summary": review.summary,
        "matter_id": matter.id,
        "client_party": matter.client_party,
        "counterparty": matter.counterparty,
        "related_parties": matter.related_parties,
        "matter_type": matter.matter_type,
        "urgent_date": matter.urgent_date.isoformat(),
        "comment": review.comment,
        "return_reason": review.return_reason,
        "engagement_snapshot": review.engagement_snapshot or {},
        "responsible_lawyer_id": review.responsible_lawyer_id,
        "responsible_lawyer_name": (lawyer.display_name or lawyer.username) if lawyer is not None else "",
        "resubmitted_from_id": review.resubmitted_from_id,
        "can_decide": can_decide,
        "can_withdraw": can_withdraw,
        "is_responsible_lawyer": is_responsible,
        "decision_label": decision_label,
        "conflict_hits": [_hit_payload(hit) for hit in matter.conflict_hits.all().order_by("id")],
    }


def decide_review(
    user,
    review_id: int,
    decision: str,
    comment: str = "",
    return_reason: str = "",
) -> tuple[int, str, dict | None]:
    review = ReviewEvent.objects.select_related("matter", "responsible_lawyer").filter(pk=review_id).first()
    if review is None or review.firm_id != user.firm_id:
        return 404, HIDDEN, None
    is_reviewer = has_role(user, REVIEWER)
    is_responsible = (
        review.kind == ReviewEvent.FILE_CASE and review.responsible_lawyer_id == user.id and is_lawyer(user)
    )
    if review.requested_by_id == user.id:
        return 403, "不能批准自己提交的操作", None
    if not is_reviewer and not is_responsible:
        return 404, HIDDEN, None
    if review.kind == ReviewEvent.CONFLICT and not is_reviewer:
        return 403, "利益冲突由指定审核人放行", None
    if review.kind == ReviewEvent.FILE_CASE and not is_responsible:
        return 403, "立案由承办律师确认", None
    if review.status != ReviewEvent.PENDING:
        return 400, "这项审核已经有决定", None
    if decision not in {"approve", "return"}:
        return 400, "请选择批准或退回", None
    if decision == "return" and not _text(return_reason):
        return 400, "请填写退回原因", None
    matter = review.matter
    if review.kind == ReviewEvent.FILE_CASE and _responsible_lawyer(matter, review.responsible_lawyer_id) is None:
        return 403, "承办资格已变化，请重新指定承办律师", None
    if decision == "approve" and review.kind == ReviewEvent.FILE_CASE:
        if (
            matter.status != PotentialMatter.CLEARED
            or not _snapshot_ready(review.engagement_snapshot)
            or review.responsible_lawyer_id is None
        ):
            return 400, "还不能立案", None
        if not _snapshot_matches(review.engagement_snapshot, matter):
            return 400, "委托内容已经变化，请重新提交立案申请", None
    with transaction.atomic():
        review.comment = _text(comment)
        review.return_reason = _text(return_reason) if decision == "return" else ""
        review.decided_by = user
        review.decided_at = timezone.now()
        if decision == "return":
            review.status = ReviewEvent.RETURNED
            if review.kind == ReviewEvent.CONFLICT:
                matter.status = PotentialMatter.DECLINED
                matter.save(update_fields=["status", "updated_at"])
                matter.conflict_hits.filter(status=ConflictHit.OPEN).update(
                    status=ConflictHit.BLOCKED,
                    decided_by=user,
                    decided_at=review.decided_at,
                )
        else:
            if review.kind == ReviewEvent.CONFLICT:
                matter.status = PotentialMatter.CLEARED
                matter.save(update_fields=["status", "updated_at"])
                matter.conflict_hits.filter(status=ConflictHit.OPEN).update(
                    status=ConflictHit.CLEARED,
                    decided_by=user,
                    decided_at=review.decided_at,
                )
            elif review.kind == ReviewEvent.FILE_CASE:
                _open_case(matter, review.responsible_lawyer, review.requested_by, review.engagement_snapshot)
            review.status = ReviewEvent.APPROVED
        review.save(update_fields=["status", "decided_by", "decided_at", "comment", "return_reason"])
        record_audit(user, f"review.{review.kind}", "已决定审核事项", target_type="review", target_id=review.id)
    review = ReviewEvent.objects.select_related("matter", "responsible_lawyer").get(pk=review.pk)
    return 200, "", review_payload(review, user)


def withdraw_filing(user, review_id: int) -> tuple[int, str, dict | None]:
    review = ReviewEvent.objects.select_related("matter", "responsible_lawyer").filter(pk=review_id).first()
    if review is None or review.firm_id != user.firm_id or not _can_see_review(user, review):
        return 404, HIDDEN, None
    if review.requested_by_id != user.id:
        return 403, "只有提交人可以撤回立案申请", None
    if review.kind != ReviewEvent.FILE_CASE:
        return 400, "这项审核不能撤回", None
    if review.status != ReviewEvent.PENDING:
        return 400, "这项审核已经有决定", None
    with transaction.atomic():
        _retire_file_review(review, "申请人撤回")
        record_audit(user, "review.file_case.withdraw", "撤回立案申请", target_type="review", target_id=review.id)
    review = ReviewEvent.objects.select_related("matter", "responsible_lawyer").get(pk=review.pk)
    payload = review_payload(review, user)
    payload["detail"] = "已撤回立案申请"
    return 200, "", payload


def _can_see_review(user, review: ReviewEvent) -> bool:
    if review.requested_by_id == user.id or review.responsible_lawyer_id == user.id:
        return can_view_matter(user, review.matter)
    return has_role(user, REVIEWER) and review.firm_id == user.firm_id


def _pending_reviews(user):
    query = Q(pk__in=[])
    if has_role(user, REVIEWER) and user.firm_id is not None:
        query = Q(firm_id=user.firm_id, kind=ReviewEvent.CONFLICT)
    if is_lawyer(user):
        query |= Q(kind=ReviewEvent.FILE_CASE, responsible_lawyer=user, firm_id=user.firm_id,
                   matter_id__in=visible_matters(user).values("pk"))
    return (
        ReviewEvent.objects.filter(query, status=ReviewEvent.PENDING)
        .exclude(requested_by=user)
        .select_related("matter")
    )


def deadline_reminders(matters, today=None) -> list[dict]:
    """A finished verification task does not retire the confirmed due date."""
    today = today or timezone.localdate()
    horizon = today + datetime.timedelta(days=7)
    matter_ids = [matter.id for matter in matters]
    reminders = []
    rows = Deadline.objects.filter(
        matter_id__in=matter_ids,
        verification_status=Deadline.VERIFIED,
        official_due_date__isnull=False,
        official_due_date__lte=horizon,
    ).order_by("official_due_date", "id")
    for deadline in rows:
        due = deadline.official_due_date
        if due < today:
            kind, label = "deadline_overdue", "已逾期"
        elif due == today:
            kind, label = "deadline_due_today", "今日到期"
        else:
            kind, label = "deadline_due_soon", "临期"
        reminders.append(
            {
                "id": deadline.id,
                "title": f"{label}：{due.isoformat()} {deadline.trigger_event}"[:200],
                "kind": kind,
                "matter_id": deadline.matter_id,
                "official_due_date": due.isoformat(),
            }
        )
    return reminders


def workbench(user, scope=None) -> dict:
    today = timezone.localdate()
    horizon = today + datetime.timedelta(days=7)
    matters = list(visible_matters(user) if scope is None else scope)
    due_soon = [_work_item(matter, "due_soon") for matter in matters if matter.urgent_date <= horizon and matter.status in OPEN_STATUSES]
    due_soon.extend(deadline_reminders(matters, today))
    pending_check = [_work_item(matter, "pending_check") for matter in matters if matter.status == PotentialMatter.CONFLICT_PENDING]
    matter_ids = [matter.id for matter in matters]
    for task in WorkTask.objects.filter(matter_id__in=matter_ids, status=WorkTask.OPEN, kind=WorkTask.VERIFY).order_by("id"):
        pending_check.append({"id": task.id, "title": task.title, "kind": "verify", "matter_id": task.matter_id})
    from apps.practice.fulfillment import fulfillment_reminders

    extra = fulfillment_reminders(matters)
    pending_check.extend(extra["pending"])
    from apps.practice.cards import card_reminders, pending_cards

    pending_check.extend(card_reminders(matters))
    unclaimed = [_work_item(matter, "unclaimed") for matter in matters if matter.assignee_id is None and matter.status in OPEN_STATUSES]
    unclaimed.extend(extra["unclaimed"])
    reviews = list(_pending_reviews(user))
    return {
        "due_soon": due_soon,
        "pending_check": pending_check,
        "pending_review": [
            {"id": review.id, "title": review.summary, "kind": "pending_review", "matter_id": review.matter_id}
            for review in reviews
        ]
        + pending_cards(user),
        "unclaimed": unclaimed,
    }


def _work_item(matter: PotentialMatter, kind: str) -> dict:
    return {"id": matter.id, "title": matter.client_party, "kind": kind}


def search_matters(user, query: str) -> dict:
    matters = visible_matters(user)
    text = query.strip()
    if text:
        matters = matters.filter(
            Q(client_party__icontains=text) | Q(counterparty__icontains=text) | Q(matter_type__icontains=text)
        )
    return {
        "results": [
            {"id": matter.id, "client_party": matter.client_party, "status": matter.status} for matter in matters
        ]
    }


def task_list(user) -> dict:
    matters = list(visible_matters(user))
    tasks = [{"id": matter.id, "title": matter.client_party, "kind": "matter"} for matter in matters]
    from apps.practice.models import WorkTask

    for task in WorkTask.objects.filter(matter__in=matters, status=WorkTask.OPEN).order_by("id"):
        tasks.append({"id": task.id, "title": task.title, "kind": task.kind, "matter_id": task.matter_id})
    tasks.extend(deadline_reminders(matters))
    return {"tasks": tasks}
