"""AI-2 联合分析与 AI-8 分批协作。所有状态改变按案件、分析轮次的顺序加锁。"""
import hashlib
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.practice import long_review, model_gateway as gateway, relations, skills, team_analysis as team
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.coverage import complete
from apps.practice.fulfillment import archive_locked
from apps.practice.model_access import active_actor, current_materials, route
from apps.practice.models import (
    AnalysisRun as Run, AnalysisStep as Step, MaterialPage, MaterialRecord,
    ModelPurpose, ModelSetting, PotentialMatter, SkillSuggestion,
)
from apps.practice.review_memory import presentation
from apps.practice.worker import worker_identity

# 两种服务端生成的无环依赖图。不能由客户端或模型追加节点、取消前置检查或更改预算。
BRANCHES = (ModelPurpose.FACT, ModelPurpose.TIMELINE)
SUMMARY = "summary"
LEASE = timedelta(minutes=2)
MAX_ATTEMPTS = 3
LIFETIME = timedelta(hours=24)
STALE = "来源、授权或配置已变更，请重新发起"
DENIED = "联合分析需要获准留存两项候选，请改用单项技能或人工核对"
CHANGED = "任务状态已变化，请刷新后核对"
FACT_SCOPE = (
    "提取材料记载的事件，包括发货、交付、签收和付款。没有金额时 amount、currency、direction 填空串。"
    "只提取有逐字原文的候选，不推断履行结果。\n"
)


@dataclass(frozen=True)
class Ticket:
    matter_id: int
    run_id: int
    name: str
    attempt: int


class Halt(Exception):
    """仅由本模块产生的固定提示，不包含模型或案件正文。"""


def _matter_lock(pk, *, skip=False):
    return PotentialMatter.objects.select_for_update(skip_locked=skip).filter(pk=pk).first()


def _snapshot(matter, focus, collaborative=False):
    if archive_locked(matter) or settings.MODEL_BACKEND not in ("fixture", "ollama"):
        raise Halt("案件已锁定或模型已停用，请人工核对")
    policies = list(ModelPurpose.objects.select_for_update().filter(
        firm=matter.firm, purpose__in=BRANCHES, enabled=True, retention=ModelPurpose.SUGGESTION,
    ).order_by("pk"))
    if len(policies) != len(BRANCHES):
        raise Halt(DENIED)
    setting = ModelSetting.objects.select_for_update().filter(firm=matter.firm).first()
    if setting is None:
        raise Halt(STALE)
    model = setting.allowed_model or settings.OLLAMA_MODEL
    routes = {policy.purpose: route(policy, setting) for policy in policies}
    if settings.MODEL_BACKEND == "ollama" and (
            not gateway.local_endpoint() or not all(gateway.local_name(r["name"]) for r in routes.values())):
        raise Halt(gateway.MANUAL)
    materials = list(current_materials(matter).select_for_update().order_by("pk"))
    pages = list(MaterialPage.objects.select_for_update().filter(material__in=materials)
                 .select_related("material").order_by("material_id", "page_number"))
    if not pages or not complete(materials, pages):
        raise Halt("有材料未解析完成或需人工辨认，请核对后重试")
    if not any([p.material_id, p.page_number] == focus for p in pages):
        raise Halt("指定来源页不可用，请核对版本和页码")
    snapshot = {
        "recipe": "facts_timeline_v2", "firm": matter.firm_id, "team": matter.team_id, "focus": focus,
        "policies": [policy.pk for policy in policies], "backend": settings.MODEL_BACKEND, "model": model,
        "skill_version": skills.SKILL_VERSION, "prompt_version": skills.PROMPT_VERSION,
        "materials": [[m.pk, m.version_number, m.sha256] for m in materials],
        "pages": [[p.pk, p.material_id, p.page_number, hashlib.sha256(p.text.encode()).hexdigest()] for p in pages],
    }
    # 未设置分流的旧快照保持兼容。改配再恢复也会更新版本，使在途旧回执失效。
    if settings.MODEL_BACKEND == "ollama" and (setting.route_revision or any(
            r["revision"] or r["digest"] for r in routes.values())):
        snapshot["routes"] = routes
    context = []
    if collaborative:
        stamp, has_hints = relations.bind(matter, pages, focus)
        if stamp:
            snapshot["relations"] = stamp
        # 按与实际请求相同的字节上限为本页线索预留空间，避免截断原句。
        budget = relations.HINT_BYTES + len(relations.FINAL_INSTRUCTION.encode()) if has_hints else 0
        plan, context = team.plan(matter, pages, focus, FACT_SCOPE + " " * budget)
        snapshot.update(plan)
    return snapshot, pages, context


def _stop(run, status, reason):
    run.status, run.reason = status, reason
    run.revision += 1
    run.save(update_fields=["status", "reason", "revision"])
    run.steps.exclude(status__in=[Step.DONE, Step.FAILED]).update(status=Step.CANCELLED, lease_until=None)
    run.steps.update(result=None)


def _handoff(run, positions, done=None):
    """在本案锁下核验已交卷的角色。重领租约不影响其他分支。"""
    if done is None:
        done = list(run.steps.filter(status=Step.DONE).order_by("name").values_list("name", "attempts", "result"))
    signature = team.digest([
        "review_v1", run.pk, str(run.request_id), run.matter_id, run.requester_id, run.session_id,
        run.revision, run.status, run.snapshot,
        run.reviewed_at.isoformat() if run.reviewed_at else None, positions, done,
    ])
    return {"digest": signature, "positions": positions}


def _validate(run, *, invalidate=True, history=None):
    if run.status not in (Run.ACTIVE, Run.REVIEW, Run.COMPLETE):
        return None
    if not invalidate and run.status != Run.COMPLETE:
        return None
    if run.status != Run.COMPLETE and run.expires_at <= timezone.now():
        _stop(run, Run.CANCELLED, "等待超时，请重新发起")
        return None
    matter = matter_for_member(run.requester, run.matter_id)
    if not matter or matter.status != PotentialMatter.FILED or not active_actor(run.requester, run.session):
        if invalidate:
            _stop(run, Run.STALE, STALE)
        return None
    try:
        collaborative = team.enabled(run.snapshot)
        focus = run.snapshot["focus"]
        if not invalidate and history is not None:
            # 个人历史列表在本案锁下仅复用上一组相同输入。授权、交接、批次及人工意见仍逐轮验证。
            key = team.digest([run.matter_id, run.requester_id, run.session_id, focus, collaborative])
            if key not in history:
                history.clear()
                history[key] = _snapshot(matter, focus, collaborative)
            base, pages, run.issue_context = history[key]
            current = base.copy()  # 下方只替换顶层键，不能将某一轮的 seal 或 checkpoints 带入下一轮。
        else:
            current, pages, run.issue_context = _snapshot(matter, focus, collaborative)
        expected = {*team.roots(current), team.COMPARE, SUMMARY} if collaborative else {*BRANCHES, SUMMARY}
        steps = list(run.steps.order_by("name").values_list("name", "attempts", "result", "status"))
        if {name for name, *_ in steps} != expected:
            raise Halt(STALE)
        done = [(name, attempts, result) for name, attempts, result, status in steps if status == Step.DONE]
        if "handoff_version" in run.snapshot:
            current["handoff_version"] = 1
            if collaborative:
                current["counter_version"] = team.counter_version()
            if not run.handoff:
                raise Halt(STALE)
        if run.handoff:
            if not isinstance(run.handoff, dict) or run.handoff != _handoff(run, run.handoff.get("positions"), done):
                if run.status == Run.ACTIVE and any(result is None for _, _, result in done):
                    _stop(run, Run.FAILED, "已交结果缺失，请重新发起")
                    return None
                raise Halt(STALE)
        elif run.status != Run.COMPLETE and not (collaborative and run.snapshot.get("seal")):
            # 旧版未封存的任务不能在升级后拼接。
            raise Halt(STALE)
        if collaborative:
            if run.snapshot["recipe"] == team.LEGACY_RECIPE:
                # 旧版已封存的整页结果仍按原摘要核验。未封存的批次不能跨版本接续。
                if not run.snapshot.get("seal") or any(start for spans in current["spans"].values()
                                                       for _, start, _ in spans):
                    raise Halt(STALE)
                current["recipe"] = team.LEGACY_RECIPE
                for key in ("spans", "fact_steps", "checkpoints"):
                    del current[key]
            else:
                # 逐批绑定已提交的候选和提取字段，重启时不能用损坏或被改写的旧片段继续汇总。
                current["checkpoints"] = {
                    name: team.digest(result) for name, _, result in done if name in current["spans"]
                }
            if run.status in (Run.REVIEW, Run.COMPLETE) or run.reviewed_at:
                results = {name: value for name, _, value in done if name != SUMMARY and value is not None}
                if set(results) != expected - {SUMMARY}:
                    raise Halt(STALE)
                current["seal"] = team.digest(results)
    except (Halt, team.Halt):
        current = None
    if current != run.snapshot:
        if invalidate:
            _stop(run, Run.STALE, STALE)
        return None
    return pages


def _payload(run):
    steps = {step.name: step for step in run.steps.order_by("id")}
    data = {
        "id": run.pk, "revision": run.revision, "status": run.status, "reason": run.reason,
        "simulated": run.snapshot["backend"] == "fixture",
        "steps": [{"name": s.name, "status": s.status, "attempts": s.attempts, "reason": s.reason}
                  for s in steps.values()],
    }
    if run.status in (Run.REVIEW, Run.COMPLETE):
        display = presentation(run)
        if display:
            data["reading"] = display
        data["focus"] = run.snapshot["focus"]
        results = {name: s.result for name, s in steps.items()}
        if team.enabled(run.snapshot):
            data["branches"] = team.branches(run.snapshot, results)
            data["report"] = dict(results[team.COMPARE], issues=run.issue_context,
                                  sources=[item[1:3] for item in run.snapshot["pages"]],
                                  versions={m[0]: m[1] for m in run.snapshot["materials"]})
        else:
            data["branches"] = {name: results[name] for name in BRANCHES}
        if run.status == Run.COMPLETE:
            data["summary"] = steps[SUMMARY].result
    return data


@transaction.atomic
def analysis_request(user, session, matter_id, payload=None):
    """读取本人最新一轮，或以唯一请求号建单。重复请求不会替换已开始的轮次。"""
    matter = _matter_lock(matter_id)
    if (not matter or matter.status != PotentialMatter.FILED or not active_actor(user, session)
            or not matter_for_member(user, matter_id)):
        return 404, HIDDEN, None
    runs = Run.objects.select_for_update().filter(matter=matter, requester=user)
    if payload is None:
        run = runs.order_by("-pk").first()
        if run:
            _validate(run)
        return 200, "", {"run": _payload(run) if run else None}
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    action = payload.get("action")
    if action == "start":
        if payload.get("mode", "basic") not in ("basic", "team"):
            return 400, "分析模式无效", None
        collaborative = payload.get("mode") == "team"
        focus = [payload.get("material_id"), payload.get("page")]
        try:
            request_id = UUID(str(payload.get("request_id")))
        except ValueError:
            return 400, "请提供唯一请求号", None
        if any(type(n) is not int or n <= 0 for n in focus):
            return 400, "请选择材料和页码", None
        previous = runs.filter(request_id=request_id).first()
        if previous:
            if previous.snapshot["focus"] != focus or team.enabled(previous.snapshot) != collaborative:
                return 409, "请求号已用于其他输入", None
            _validate(previous)
            return 200, "", {"run": _payload(previous)}
        pending = runs.filter(status__in=[Run.ACTIVE, Run.REVIEW]).first()
        if pending and _validate(pending):
            return 409, "已有联合分析，请先处理或取消", None
        for purpose in BRANCHES:
            skills.ensure_purpose(matter.firm, purpose)
        skills.ensure_model_setting(matter.firm)
        try:
            snapshot, _, _ = _snapshot(matter, focus, collaborative)
        except (Halt, team.Halt) as exc:
            return 400, str(exc), None
        snapshot["handoff_version"] = 1
        if collaborative:
            snapshot["counter_version"] = team.counter_version()
        run = Run.objects.create(matter=matter, requester=user, session=session, snapshot=snapshot,
                                 request_id=request_id, expires_at=timezone.now() + LIFETIME)
        run.handoff = _handoff(run, [])
        run.save(update_fields=["handoff"])
        roots = team.roots(snapshot) if collaborative else BRANCHES
        waiting = [team.COMPARE, SUMMARY] if collaborative else [SUMMARY]
        Step.objects.bulk_create([Step(run=run, name=name, status=Step.READY) for name in roots]
                                 + [Step(run=run, name=name) for name in waiting])
        record_audit(user, "analysis.start", "发起联合分析", target_type="analysis", target_id=run.pk)
        return 201, "", {"run": _payload(run)}

    if (action not in ("cancel", "review") or type(payload.get("run_id")) is not int
            or type(payload.get("revision")) is not int):
        return 400, "请指定操作、轮次和版本", None
    run = runs.filter(pk=payload["run_id"]).first()
    if not run:
        return 404, HIDDEN, None
    _validate(run)
    if run.status == Run.STALE:
        return 409, STALE, None
    positions = payload.get("positions", [])
    if "positions" in payload and (action != "review" or not team.enabled(run.snapshot)
                                   or not isinstance(positions, list)
                                   or any(p not in ("pending", "retain", "supplement") for p in positions)):
        return 400, "请逐项核对异议处理方式", None
    if action == "cancel" and run.status == Run.CANCELLED:
        return 200, "", {"run": _payload(run)}
    if action == "review" and run.reviewed_at and run.status in (Run.ACTIVE, Run.COMPLETE):
        reviewed_revision = run.revision - (2 if run.status == Run.COMPLETE else 1)
        if payload["revision"] != reviewed_revision or positions != run.handoff.get("positions", []):
            return 409, CHANGED, None
        return 200, "", {"run": _payload(run)}
    if run.revision != payload["revision"] or run.status not in (Run.ACTIVE, Run.REVIEW):
        return 409, CHANGED, None
    if action == "cancel":
        _stop(run, Run.CANCELLED, "发起人已取消")
        record_audit(user, "analysis.cancel", "取消联合分析", target_type="analysis", target_id=run.pk)
    else:
        if run.status != Run.REVIEW or not _joined(run):
            return 409, CHANGED, None
        if "positions" in payload:
            report = run.steps.get(name=team.COMPARE).result
            if len(positions) != len(report["objections"]) + len(report.get("counterpoints", [])):
                return 400, "请逐项核对异议处理方式", None
        run.reviewed_at, run.status = timezone.now(), Run.ACTIVE
        run.revision += 1
        run.snapshot["handoff_version"] = 1
        if team.enabled(run.snapshot):
            run.snapshot["counter_version"] = team.counter_version()
        run.handoff = _handoff(run, positions)
        run.save(update_fields=["reviewed_at", "status", "revision", "handoff", "snapshot"])
        run.steps.filter(name=SUMMARY, status=Step.WAITING).update(status=Step.READY)
        message = "已核对多角色候选与异议并请求汇总" if team.enabled(run.snapshot) else "已核对两路候选并请求汇总"
        record_audit(user, "analysis.review", message, target_type="analysis", target_id=run.pk)
    return 200, "", {"run": _payload(run)}


def _results(run):
    return dict(run.steps.filter(status=Step.DONE, result__isnull=False).exclude(name=SUMMARY)
                .values_list("name", "result"))


def _joined(run):
    required = [*team.roots(run.snapshot), team.COMPARE] if team.enabled(run.snapshot) else BRANCHES
    return run.steps.filter(name__in=required, status=Step.DONE, result__isnull=False).count() == len(required)


def _fail(run, step, reason):
    step.status, step.reason, step.lease_until = Step.FAILED, reason, None
    step.save(update_fields=["status", "reason", "lease_until"])
    _stop(run, Run.FAILED, reason)


def claim():
    now = timezone.now()
    eligible = (Q(status=Step.READY, retry_at__lte=now) | Q(status=Step.RUNNING, lease_until__lte=now))
    candidates = Step.objects.filter(eligible, run__status=Run.ACTIVE).order_by("pk")
    for pk, matter_id, run_id in candidates.values_list("pk", "run__matter_id", "run_id").iterator():
        with transaction.atomic():
            if not _matter_lock(matter_id, skip=True):
                continue
            run = Run.objects.select_for_update().filter(pk=run_id, status=Run.ACTIVE).first()
            if not run:
                continue
            step = run.steps.filter(eligible, pk=pk).first()
            if not step or not _validate(run):
                continue
            if step.name == team.COMPARE and set(_results(run)) != set(team.roots(run.snapshot)):
                _fail(run, step, "原文或批次未完成，不能对照")
                continue
            if step.name == SUMMARY and (not run.reviewed_at or not _joined(run)):
                _fail(run, step, "前置项缺失，请重新发起")
                continue
            if step.attempts >= MAX_ATTEMPTS:
                _fail(run, step, "任务多次超时，请人工核对")
                continue
            step.attempts += 1
            step.status, step.worker = Step.RUNNING, worker_identity()
            step.lease_until = timezone.now() + LEASE
            step.reason = ""
            step.save()
            return Ticket(matter_id, run_id, step.name, step.attempts)
    return None


def _locked(ticket):
    _matter_lock(ticket.matter_id)
    run = Run.objects.select_for_update().filter(pk=ticket.run_id, matter_id=ticket.matter_id,
                                                status=Run.ACTIVE).first()
    if not run:
        return None
    step = run.steps.filter(name=ticket.name, status=Step.RUNNING, attempts=ticket.attempt,
                            lease_until__gt=timezone.now()).first()
    if not step:
        return None
    pages = _validate(run)
    if not pages or step.lease_until <= timezone.now():
        return None
    return run, step, pages


@transaction.atomic
def inputs(ticket):
    current = _locked(ticket)
    if not current:
        return None
    run, _, pages = current
    if ticket.name in run.snapshot.get("spans", {}):
        spans = run.snapshot["spans"][ticket.name]
        pages = long_review.portion(pages, spans)
        for page, (_, start, end) in zip(pages, spans, strict=True):
            if hasattr(page, "relation_context"):
                goal, events = page.relation_context
                local = [e for e in events if start <= e["start"] and e["end"] <= end]
                if local and ticket.name in run.snapshot["fact_steps"]:
                    page.relation_context = goal, local
                else:
                    del page.relation_context
    elif ticket.name == ModelPurpose.FACT:
        pages = [p for p in pages if [p.material_id, p.page_number] == run.snapshot["focus"]]
    return run.snapshot, pages


def _summary(run):
    # 只引用同轮已提交的结果，保留双方的待核意见，不能自动确认任何案件事实。
    results = _results(run)
    branches = team.branches(run.snapshot, results) if team.enabled(run.snapshot) else results
    summary = {
        "counts": {name: len(rows) for name, rows in branches.items()},
        "unresolved": sum(bool(item["unknown"] or item["refusal"] or item.get("observed", {}).get("uncertain"))
                          for rows in branches.values() for item in rows),
        "pages": len(run.snapshot["pages"]),
    }
    if team.COMPARE in results:
        report = results[team.COMPARE]
        size = len(report["objections"]) + len(report.get("counterpoints", []))
        positions = run.handoff.get("positions") or ["pending"] * size
        summary["positions"] = positions
        # 编号与专业复核区一致。原文反对意见独立列出，不能被人的处理选择覆盖。
        summary["review"] = {
            code: [i for i, choice in enumerate(positions, 1) if choice == code]
            for code in ("pending", "retain", "supplement")
        }
        summary["review"]["opposed"] = [
            i for i, item in enumerate(report["objections"], 1) if not item["cited"]
        ]
    return summary


def _checked_rows(run, name, pages, rows):
    if name in run.snapshot.get("spans", {}):
        pages = long_review.portion(pages, run.snapshot["spans"][name])
        name = ModelPurpose.TIMELINE if name in run.snapshot["batches"] else ModelPurpose.FACT
    if name not in BRANCHES or not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        return False
    sources = {(p.material_id, p.page_number, p.material.version_number): p.text for p in pages}
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != SkillSuggestion.PROPOSED:
            return False
        if row.get("kind") != skills.SKILL_KIND[name] or not row.get("candidate") or row.get("supports") is False:
            return False
        if not all(isinstance(row.get(field), str) for field in ("candidate", "support_quote", "unknown", "refusal", "next_step")):
            return False
        key = (row.get("material_id"), row.get("page_number"), row.get("material_version"))
        if any(type(n) is not int for n in key):
            return False
        if name == ModelPurpose.FACT and list(key[:2]) != run.snapshot["focus"]:
            return False
        if key not in sources or not skills.quote_on_page(sources[key], row.get("support_quote") or ""):
            return False
    return True


@transaction.atomic
def settle(ticket, rows=None, *, retry=False, failure=""):
    current = _locked(ticket)
    if not current:
        return False
    run, step, pages = current
    if failure:
        _fail(run, step, failure)
        return False
    if retry and step.attempts < MAX_ATTEMPTS:
        step.status, step.reason = Step.READY, "推理暂不可用，等待重试"
        step.retry_at = timezone.now() + timedelta(seconds=2 ** step.attempts)
        step.lease_until = None
        step.save()
        return True
    if step.name == SUMMARY:
        if not run.reviewed_at or not _joined(run):
            _fail(run, step, "前置项缺失，请重新发起")
            return False
        step.result = _summary(run)
    elif step.name in (team.CHECK, team.EVIDENCE, team.COMPARE):
        try:
            if step.name == team.CHECK:
                step.result = team.independent(pages)
            elif step.name == team.EVIDENCE:
                step.result = team.review_issues(run.issue_context)
            else:
                results = _results(run)
                if set(results) != set(team.roots(run.snapshot)):
                    raise team.Halt("批次或原文复核缺失，不能对照")
                step.result = team.reconcile(run.snapshot, pages, results)
        except team.Halt as exc:
            _fail(run, step, str(exc))
            return False
        if step.lease_until <= timezone.now():
            return False
    else:
        if not _checked_rows(run, step.name, pages, rows):
            _fail(run, step, "未取得完整候选，请人工核对")
            return False
        if team.enabled(run.snapshot):
            try:
                rows = long_review.annotate(rows, pages, run.snapshot["spans"][step.name])
            except ValueError:
                _fail(run, step, "引文在本段无法唯一定位，请人工核对")
                return False
            if step.name in run.snapshot["fact_steps"] and not relations.consistent(pages, rows):
                _fail(run, step, "付款候选未保留已勾选的完整原句，请人工核对。")
                return False
            run.snapshot["checkpoints"][step.name] = team.digest(rows)
        step.result = rows
    step.status, step.lease_until = Step.DONE, None
    step.save()
    if step.name == SUMMARY:
        run.status, run.completed_at = Run.COMPLETE, timezone.now()
        record_audit(run.requester, "analysis.complete", "生成联合分析供人工参考",
                     target_type="analysis", target_id=run.pk)
    elif _joined(run):
        run.status = Run.REVIEW
        if team.enabled(run.snapshot):
            run.snapshot["seal"] = team.digest(_results(run))
    elif team.enabled(run.snapshot) and set(_results(run)) == set(team.roots(run.snapshot)):
        run.steps.filter(name=team.COMPARE, status=Step.WAITING).update(status=Step.READY)
    run.revision += 1
    run.handoff = _handoff(run, run.handoff.get("positions", []))
    run.save(update_fields=["status", "completed_at", "revision", "snapshot", "handoff"])
    return True


def execute(ticket):
    work = inputs(ticket)
    if not work:
        return False
    snapshot, pages = work
    if ticket.name in (SUMMARY, team.CHECK, team.EVIDENCE, team.COMPARE):
        return settle(ticket)
    purpose = ticket.name
    if ticket.name in snapshot.get("spans", {}):
        purpose = ModelPurpose.TIMELINE if ticket.name in snapshot["batches"] else ModelPurpose.FACT

    def recheck():
        if not inputs(ticket):
            raise gateway.AccessChanged(409, CHANGED)

    if snapshot["backend"] == "fixture":
        drafts = skills._fixture_drafts(purpose, pages, "", "")
    else:
        pairs = [(p.page_number, p.text) for p in pages]
        if purpose == ModelPurpose.FACT and team.enabled(snapshot):
            span = snapshot["spans"][ticket.name][0]
            hint = relations.hint(pages[0], span)
            prompt = team.fact_prompt(FACT_SCOPE + hint, pairs[0])
            if hint:
                prompt += relations.FINAL_INSTRUCTION
        else:
            prompt = skills.model_prompt(purpose, pairs)
            if purpose == ModelPurpose.FACT:
                prompt = FACT_SCOPE + prompt
        selected = (snapshot["routes"][purpose] if "routes" in snapshot
                    else {"name": snapshot["model"], "digest": ""})
        request = gateway.ModelRequest(purpose, "case", ModelPurpose.SUGGESTION, selected["name"], prompt,
                                       digest=selected["digest"])
        try:
            reply = gateway.invoke(request, recheck)
        except gateway.AccessChanged:
            return False
        if reply.status == "blocked":
            return settle(ticket, failure="输入超限或模型策略不允许，请改用单项技能或人工核对")
        if reply.status == "invalid":
            return settle(ticket, failure="模型未返回有效候选，请人工核对")
        if reply.status != "candidate":
            return settle(ticket, retry=True)
        drafts, _ = skills._model_drafts(purpose, pages, "", "", reply.text)
    rows = [skills._ephemeral_payload(item) for item in drafts]
    for row in rows:
        # 联合分析只保存待核候选，不产生可在单项技能入口采纳的建议编号。
        for key in ("id", "stored", "record_version"):
            row.pop(key, None)
    return settle(ticket, rows)


def process_analysis():
    # 没有后续请求时也让超时的人工等待结束。
    for pk, mid in Run.objects.filter(status=Run.REVIEW, expires_at__lte=timezone.now()).values_list("pk", "matter_id"):
        with transaction.atomic():
            if _matter_lock(mid, skip=True):
                run = Run.objects.select_for_update().filter(pk=pk, status=Run.REVIEW).first()
                if run:
                    _validate(run)
    ticket = claim()
    if not ticket:
        return 0
    try:
        execute(ticket)
    except (ValueError, TypeError, ArithmeticError, KeyError, RecursionError):
        # 单个损坏的候选不得中止同进程的材料解析。异常详情可能含正文。
        settle(ticket, failure="候选处理异常，请人工核对")
    return 1
