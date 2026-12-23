"""AI-13。只从当前授权和业务记录推导候选待办，不写入责任人或期限。"""
from collections import Counter
from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.accounts.models import TeamMembership
from apps.accounts.roles import ADMIN, LAWYER, OTHER_LAWYER
from apps.practice.access import CASE_PURPOSE, HIDDEN, visible_matters, workbench
from apps.practice.model_access import active_actor
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import (
    AuthorizationScope, CaseMember, Deadline, HandoverRecord, PotentialMatter, WorkTask,
)
from apps.practice.retrieval import check_restore


def followup_state(user, matters):
    """每案一行。只保留授权范围内的编号、分工及风险类别，供工作台和实时检查共用。"""
    today = timezone.localdate()
    owner = OuterRef("assignee_id")
    target = OuterRef("pk")
    scopes = AuthorizationScope.objects.filter(
        matter_id=target, user_id=owner, purpose=CASE_PURPOSE, revoked_at=None,
        user__firm_id=user.firm_id, user__is_active=True, user__groups__name__in=(LAWYER, OTHER_LAWYER),
    )
    member = CaseMember.objects.filter(matter_id=target, user_id=owner)
    team = TeamMembership.objects.filter(team_id=OuterRef("team_id"), user_id=owner)
    handovers = HandoverRecord.objects.filter(matter_id=target, status=HandoverRecord.UNCLAIMED)
    deadlines = Deadline.objects.filter(matter_id=target)
    due = deadlines.filter(verification_status=Deadline.VERIFIED)
    tasks = WorkTask.objects.filter(matter_id=target, status=WorkTask.OPEN)
    rows = matters.filter(status=PotentialMatter.FILED).exclude(standing__closed=True).annotate(
        covered=Exists(scopes) & Exists(member) & Exists(team),
        unsigned=Exists(handovers),
        overdue=Exists(due.filter(official_due_date__lt=today)),
        due_today=Exists(due.filter(official_due_date=today)),
        soon=Exists(due.filter(official_due_date__gt=today, official_due_date__lte=today + timedelta(days=7))),
        unchecked=Exists(deadlines.filter(verification_status=Deadline.UNVERIFIED)),
        performance=Exists(tasks.filter(kind=WorkTask.PERFORMANCE)),
        card_review=Exists(tasks.filter(kind=WorkTask.CARD_REVIEW)),
        card_question=Exists(tasks.filter(kind=WorkTask.CARD_FOLLOWUP)),
    ).order_by("id").values_list(
        "id", "assignee_id", "covered", "unsigned", "overdue", "due_today", "soon", "unchecked",
        "performance", "card_review", "card_question", named=True,
    )
    state = []
    for row in rows:
        reasons = []
        if row.unsigned:
            reasons.append("handover")
        if not row.covered:
            reasons.append("owner")
        if row.overdue:
            reasons.append("overdue")
        if row.due_today:
            reasons.append("today")
        if row.soon:
            reasons.append("soon")
        if row.unchecked:
            reasons.append("verify")
        if row.card_review:
            reasons.append("card_review")
        elif row.card_question:
            reasons.append("card_question")
        if row.performance:
            reasons.append("performance")
        if reasons:
            state.append((row.id, row.covered and row.assignee_id == user.pk, tuple(reasons)))
    return tuple(state)


def _band(count):
    # 零和小样本使用同一个返回值，避免通过缺少字段判断某类风险是否存在。
    if count < 3:
        return "hidden"
    return "3–9" if count < 10 else "10+"


def summarize(state, admin):
    items = []
    counts = Counter()
    for mid, mine, reasons in state:
        gap = "handover" in reasons or "owner" in reasons
        if mine or gap or "card_review" in reasons:
            items.append({"matter_id": mid, "mine": mine, "reasons": reasons})
        if gap:
            counts["gap"] += 1
        if any(code in reasons for code in ("overdue", "today", "soon", "verify")):
            counts["deadline"] += 1
        if "card_review" in reasons:
            counts["card"] += 1
        if "performance" in reasons:
            counts["performance"] += 1
    items.sort(key=lambda item: (
        "overdue" not in item["reasons"], "today" not in item["reasons"],
        not {"handover", "owner"}.intersection(item["reasons"]), item["matter_id"],
    ))
    risks = None
    if admin:
        risks = {key: _band(counts[key]) for key in ("gap", "deadline", "card", "performance")}
    return {"items": items, "risks": risks}


def checked_workbench(user, session):
    check_restore()
    scope = visible_matters(user)
    visible = frozenset(scope.values_list("id", flat=True))
    roles = frozenset(user.groups.values_list("name", flat=True))
    state = followup_state(user, scope)
    body = workbench(user, scope.filter(pk__in=visible))
    body["followups"] = summarize(state, ADMIN in roles)
    check_restore()
    if (visible != frozenset(visible_matters(user).values_list("id", flat=True))
            or roles != frozenset(user.groups.values_list("name", flat=True))
            or state != followup_state(user, visible_matters(user))
            or not active_actor(user, session)):
        raise AccessChanged(403, HIDDEN)
    return body
