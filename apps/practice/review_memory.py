"""AI-9。仅在交付时调整阅读顺序和核对提示，不改变分析输入、结论或审核关口。"""
from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.accounts.models import Team, User
from apps.accounts.roles import ADMIN, REVIEWER
from apps.practice.access import HIDDEN, has_role, is_lawyer, matter_for_member, visible_matters
from apps.practice.fulfillment import archive_locked
from apps.practice.model_access import active_actor
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import AnalysisRun, Issue, PotentialMatter, ReviewMemory as Memory, ReviewMemoryUse
from apps.practice.retrieval import check_restore

PREFERENCES = {"quote_first": "原文在前", "candidate_first": "候选在前（默认）"}
CHECKS = {
    "acceptance": "核对检验条款和双方签署记录，签收与质量验收分开判断。",
    "payer": "核对付款主体、委托关系、流水和款项归属。",
    "date": "核对日期、批次及原始凭证，保留相反记录。",
    "authority": "核对授权范围和有效期，区分谈判与签约权限。",
}
SHARED = ("team", "firm")
PRIVATE = ("personal", "feedback")
STALE = (409, "记录、来源或权限已变化，请刷新后再核对", None)
INVALID = (400, "请核对用途、来源、选择项和有效期", None)
HIDDEN_RESULT = (404, HIDDEN, None)


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _teams(user):
    return Team.objects.filter(firm_id=user.firm_id, memberships__user=user)


def _visible(user, matter):
    query = Memory.objects.filter(firm_id=user.firm_id)
    if matter:
        return query.filter(matter=matter).filter(Q(scope="case") | Q(scope="feedback", author=user))
    shares = Q(scope="firm") | Q(scope="team", team__in=_teams(user))
    if not has_role(user, REVIEWER):
        shares &= Q(author=user) | Q(status="active")
    return query.filter(matter=None).filter(Q(scope="personal", author=user) | shares)


def _valid(row, now):
    if row.expires_at <= now:
        return False
    if row.scope == "case":
        return (row.issue_id is not None and row.issue.matter_id == row.matter_id
                and row.issue.record_version == row.issue_version)
    if row.scope == "feedback":
        return (row.source_id is not None and row.source.matter_id == row.matter_id
                and row.source.requester_id == row.author_id and row.source.status == AnalysisRun.COMPLETE
                and row.source.revision == row.source_revision)
    if row.scope in SHARED and row.status == "pending":
        authors = User.objects.filter(pk=row.author_id, is_active=True, firm_id=row.firm_id)
        if row.scope == "firm":
            return authors.filter(groups__name=ADMIN).exists()
        return authors.filter(memberships__team_id=row.team_id).exists()
    if row.scope in SHARED and row.status == "active":
        if not row.reviewer_id or row.reviewer_id == row.author_id or not row.reviewed_at:
            return False
        reviewers = User.objects.filter(pk=row.reviewer_id, is_active=True, firm_id=row.firm_id, groups__name=REVIEWER)
        if row.scope == "team":
            reviewers = reviewers.filter(memberships__team_id=row.team_id)
        return reviewers.exists()
    return True


def _actions(user, row, valid):
    own = row.author_id == user.pk
    reviewer = row.scope in SHARED and has_role(user, REVIEWER)
    manager = own or reviewer or (row.scope == "case" and is_lawyer(user))
    if row.status == "withdrawn":
        return ["delete"] if own and row.scope in PRIVATE else []
    actions = ["withdraw"] if manager else []
    if own and row.scope in PRIVATE:
        actions.append("delete")
    if not valid:
        return actions
    if row.status == "pending" and reviewer and not own:
        actions.append("approve")
    if manager and row.status == "active":
        actions.append("pause")
    if own and (row.scope != "firm" or has_role(user, ADMIN)) and (row.scope != "case" or is_lawyer(user)):
        actions.append("correct")
        if row.status == "paused":
            actions.append("resume")
    return actions


def _view(user, matter):
    now = timezone.now()
    rows = list(_visible(user, matter).select_related("issue", "team", "source").order_by("-pk"))
    applied = {}
    permitted = visible_matters(user).filter(status=PotentialMatter.FILED)
    uses = ReviewMemoryUse.objects.filter(memory__in=rows, run__matter__in=permitted, run__requester=user)
    for memory, version, run in uses.values_list("memory_id", "revision", "run_id").order_by("run_id"):
        applied.setdefault(memory, []).append([version, run])
    locked = matter and archive_locked(matter)
    items = []
    for row in rows:
        valid = _valid(row, now)
        actions = _actions(user, row, valid)
        if locked:
            actions = [op for op in actions if row.scope == "feedback" and op in ("withdraw", "delete")]
        items.append(dict(id=row.pk, revision=row.revision, scope=row.scope, code=row.code,
                          status=row.status, valid=valid, expires=row.expires_at.isoformat(),
                          created=row.created_at.isoformat(), mine=row.author_id == user.pk,
                          team=row.team.name if row.team_id else None, issue=row.issue_id,
                          issue_version=row.issue_version, source=row.source_id, approved=bool(row.reviewed_at),
                          uses=applied.get(row.pk, []), actions=actions))
    return dict(records=items, preferences=PREFERENCES, checks=CHECKS,
                teams=[] if matter else list(_teams(user).values("id", "name")),
                firm_submit=not matter and has_role(user, ADMIN), case_submit=bool(matter and not locked and is_lawyer(user)),
                issues=list(Issue.objects.filter(matter=matter).values("id", "title", "record_version")) if matter else [])


def _create(user, matter, data):
    scope = data.get("scope")
    extras = {"personal": set(), "team": {"team"}, "firm": set(), "case": {"issue", "issue_version"},
              "feedback": {"run", "revision"}}
    if not isinstance(scope, str) or scope not in extras or bool(matter) != (scope in ("case", "feedback")):
        return None, INVALID
    if set(data) != {"action", "scope", "code", "days"} | extras[scope]:
        return None, INVALID
    if type(data["days"]) is not int or not 1 <= data["days"] <= 365:
        return None, INVALID
    row = Memory(firm_id=user.firm_id, author=user, matter=matter, scope=scope,
                 status="pending" if scope in SHARED else "active",
                 expires_at=timezone.now() + timedelta(days=data["days"]))
    if scope == "team":
        if not _id(data["team"]) or not _teams(user).filter(pk=data["team"]).exists():
            return None, HIDDEN_RESULT
        row.team_id = data["team"]
    if scope == "firm" and not has_role(user, ADMIN):
        return None, HIDDEN_RESULT
    if scope == "case":
        if not is_lawyer(user) or not _id(data["issue"]) or not _id(data["issue_version"]):
            return None, HIDDEN_RESULT
        row.issue = Issue.objects.select_for_update().filter(matter=matter, pk=data["issue"]).first()
        if not row.issue or row.issue.record_version != data["issue_version"]:
            return None, STALE
        row.issue_version = row.issue.record_version
    if scope == "feedback":
        from apps.practice.analysis import _validate

        if not _id(data["run"]) or not _id(data["revision"]):
            return None, INVALID
        run = AnalysisRun.objects.select_for_update().filter(
            matter=matter, requester=user, status=AnalysisRun.COMPLETE, pk=data["run"]).first()
        if not run or run.revision != data["revision"] or not _validate(run):
            return None, STALE
        row.source, row.source_revision = run, run.revision
    return row, None


@transaction.atomic
def memory_request(user, session, matter_id=None, data=None):
    try:
        check_restore()
    except AccessChanged as exc:
        return exc.response
    matter = None
    if matter_id is not None:
        matter = PotentialMatter.objects.select_for_update().filter(pk=matter_id, firm_id=user.firm_id).first()
        if not matter or matter.status != PotentialMatter.FILED or not matter_for_member(user, matter_id):
            return HIDDEN_RESULT
        if data is not None and archive_locked(matter) and data.get("action") not in ("withdraw", "delete"):
            return 403, "案件已锁定，不能更改案内记录", None
    if not active_actor(user, session):
        return HIDDEN_RESULT
    if data is None:
        return 200, "", _view(user, matter)
    User.objects.select_for_update(no_key=True).get(pk=user.pk)
    action = data.get("action")
    if action == "create":
        row, error = _create(user, matter, data)
        if error:
            return error
    else:
        keys = {"action", "id", "revision"} | ({"code"} if action == "correct" else set())
        if set(data) != keys or not _id(data["id"]) or not _id(data["revision"]):
            return INVALID
        row = _visible(user, matter).select_for_update().filter(pk=data["id"]).first()
        if not row:
            return HIDDEN_RESULT
        if matter and archive_locked(matter) and row.scope != "feedback":
            return 403, "案件已锁定，不能更改案内记录", None
        if row.revision != data["revision"] or action not in _actions(user, row, _valid(row, timezone.now())):
            return STALE
        row.revision += 1
        if action == "approve":
            row.reviewer, row.reviewed_at, row.status = user, timezone.now(), "active"
        elif action in ("correct", "resume"):
            row.reviewer, row.reviewed_at = None, None
            if action == "resume" or row.status != "paused":
                row.status = "pending" if row.scope in SHARED else "active"
        elif action == "pause":
            row.status = "paused"
        elif action == "withdraw":
            row.status = "withdrawn"
    if action in ("create", "correct"):
        row.code = data["code"]
        if not isinstance(row.code, str) or row.code not in (PREFERENCES if row.scope == "personal" else CHECKS):
            return INVALID
    if action == "delete":
        row.delete()
    else:
        if row.status == "active" and row.scope in PRIVATE:
            others = Memory.objects.filter(firm_id=user.firm_id, author=user, scope=row.scope,
                                           status="active").exclude(pk=row.pk)
            if row.scope == "feedback":
                others = others.filter(source=row.source, code=row.code)
            if others.filter(expires_at__gt=timezone.now()).exists():
                return STALE
            others.update(status="withdrawn", revision=F("revision") + 1)
        row.save()
    record_audit(user, "memory." + action, "更新阅读与核对设置", target_type="memory",
                 target_id=row.pk, anonymous=row.scope in PRIVATE)
    return 200, "", _view(user, matter)


def presentation(run):
    """只在用户有权读取候选时调用。对同一轮、同一版本的展示只记一次。"""
    try:
        check_restore()
    except AccessChanged:
        return None
    user, matter = run.requester, run.matter
    global_rows = _visible(user, None).filter(Q(team=None) | Q(team_id=matter.team_id))
    records = ((global_rows | _visible(user, matter)).filter(status="active", expires_at__gt=timezone.now())
               .select_related("issue", "source").select_for_update(of=("self",)).order_by("pk"))
    now = timezone.now()
    rows = [row for row in records if _valid(row, now)]
    if not rows:
        return None
    counts = Counter(r.code for r in rows if r.scope == "feedback")
    seen, reminders = set(), []
    preference = None
    for row in rows:
        if row.scope == "personal":
            preference = row.code
        elif row.scope == "feedback":
            if row.code not in seen:
                seen.add(row.code)
                reminders.append(dict(scope=row.scope, text=CHECKS[row.code], count=counts[row.code]))
        else:
            reminders.append(dict(scope=row.scope, text=CHECKS[row.code], issue=row.issue_id))
    seen_versions = set(ReviewMemoryUse.objects.filter(run=run).values_list("memory_id", "revision"))
    ReviewMemoryUse.objects.bulk_create([
        ReviewMemoryUse(memory=row, revision=row.revision, run=run)
        for row in rows if (row.pk, row.revision) not in seen_versions
    ], ignore_conflicts=True)
    return dict(preference=preference, reminders=reminders)
