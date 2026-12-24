"""仅限内部的方案文书。每次读取、送审和复核都用当前依据重建，绝不签发。"""
from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.practice import draft_checks, legal_sources, payment_terms
from apps.practice.access import HIDDEN, is_lawyer, matter_for_member
from apps.practice.decisions import _active_authorization
from apps.practice.fulfillment import archive_locked
from apps.practice.model_access import active_actor
from apps.practice.model_gateway import AccessChanged
from apps.practice.models import DecisionRecord, DraftReview, ModelPurpose, PotentialMatter
from apps.practice.retrieval import check_restore
from apps.practice.skills import ensure_purpose
from apps.practice.team_analysis import digest

INVALID = "请核对文书、用途、接收方和引用。"
STALE = "文书版本或依据已变化，请重新读取。"
PURPOSES = {"discuss": "协商说明", "sign": "签约前条款核对"}
RECIPIENTS = ("client", "counterparty")


def load(user, session, decision_id):
    check_restore()
    mid = DecisionRecord.objects.filter(pk=decision_id).values_list("matter_id", flat=True).first()
    if not mid or not active_actor(user, session) or not matter_for_member(user, mid):
        raise AccessChanged(404, HIDDEN)
    matter = PotentialMatter.objects.select_for_update().get(pk=mid)
    if matter.status != PotentialMatter.FILED or not matter_for_member(user, mid):
        raise AccessChanged(404, HIDDEN)
    policy = ensure_purpose(matter.firm, ModelPurpose.DRAFT)
    policy = ModelPurpose.objects.select_for_update().get(pk=policy.pk)
    if not policy.enabled or policy.retention != ModelPurpose.SUGGESTION:
        raise AccessChanged(403, "当前用途未启用或仅允许匿名计数，不能留存或读取送审记录。")
    decision = DecisionRecord.objects.select_for_update().get(pk=decision_id, matter=matter)
    return decision, decision.draft_reviews.select_related("actor", "submission__actor").order_by("-id").first()


def eligible(actor, matter):
    return active_actor(actor, None) and bool(matter_for_member(actor, matter.pk))


def compose(decision, purpose, recipient, name, text, citation):
    """送审稿和内部底稿分开。客户指示、抵扣过程与授权凭证只供复核。"""
    heading = "现将拟议方案列明如下，供协商。" if purpose == "discuss" else "签约前请核对下列条款。"
    source = f"方案 #{decision.pk} 第 {decision.plan_version} 版 · 记录版本 {decision.record_version}"
    paragraphs = [
        dict(text=f"致{name}：{heading}", source="本案客户" if recipient == "client" else "本案相对方"),
        dict(text=text, source=source),
    ]
    if citation:
        paragraphs.append(dict(text=f"相关原文（适用性待核）：“{citation['text']}”", source=citation["source"]))
    return paragraphs


def report(user, decision, last, proposal=None):
    matter = decision.matter
    today = timezone.localdate()
    purpose, recipient, legal = ("discuss", "client", None) if not last else (last.purpose, last.recipient, last.legal)
    text = decision.approved_body.strip()
    if proposal:
        purpose, recipient, legal = proposal["purpose"], proposal["recipient"], proposal["legal"]
        text = proposal["text"].strip()
    name = matter.client_party if recipient == "client" else matter.counterparty
    edition = legal_sources.active_edition(matter.firm_id, lock=True)
    balance, cites, errors, pages = draft_checks.recompute(decision)
    problems, warnings, disputes = draft_checks.inspect_terms(decision, text, balance)
    errors.extend(problems)
    if not name.strip():
        errors.append("接收方尚未登记。")
    auth = _active_authorization(decision)
    voucher = None
    if auth and auth.matter_id == matter.pk:
        voucher = dict(id=auth.pk, scope=auth.scope, voucher=auth.voucher, authorizer=auth.authorizer,
                       valid_until=auth.valid_until.isoformat(), confirmed_by=auth.confirmed_by_id)
    if purpose == "sign" and (not voucher or not auth.confirmed_by_id or not auth.voucher.strip()
                              or not auth.scope.strip() or not auth.authorizer.strip()):
        errors.append("缺少本方案当前有效的独立签约凭证，客户指示和内部复核均不能代替签约授权。")
    elif purpose == "sign" and (draft_checks.limited_authority(auth.scope)
                                 or draft_checks.limited_authority(auth.voucher)):
        errors.append("签约授权受限或仍需确认，请承办律师重新核实授权。")
    elif purpose == "sign" and payment_terms.outside_scope(auth.scope, text, matter.counterparty):
        errors.append("付款对象、金额或条件与签约授权范围无法对应，请重新核实授权。")
    citation = draft_checks.check_citation(edition, legal)
    if legal and not citation:
        errors.append("法源、时段、版本或引文未通过核验，请对照当前获准原文。")
    if citation:
        disputes.append("逐字匹配不能证明适用。请核对完整上下文、事实前提、适用条件和例外。")
    locked = archive_locked(matter)
    if locked:
        errors.append("案件已锁定。")
    paragraphs = [] if errors else compose(decision, purpose, recipient, name, text, citation)
    basis = digest(["draft-v1", paragraphs, decision.pk, decision.plan_version, decision.record_version, decision.status,
                    decision.approved_body, decision.client_instruction, decision.basis_balance_id,
                    matter.assignee_id, matter.scope, matter.instruction_authority, matter.authorization_basis,
                    purpose, recipient, name, text, voucher, cites, pages, legal, citation,
                    edition.digest if legal and edition else None, errors, warnings, disputes, today.isoformat()])
    status = "new"
    submission = None
    if last:
        submission = last.submission or last
        status = last.action
        if status in ("submit", "approve") and (
                last.basis != basis or submission.basis != basis or errors or last.valid_until < today
                or last.restored_at or submission.restored_at
                or not eligible(submission.actor, matter)
                or (status == "approve" and (not eligible(last.actor, matter) or not is_lawyer(last.actor)))):
            status = "stale"
    review = (status == "submit" and submission.actor_id != user.pk and is_lawyer(user))
    return dict(status=status, revision=last.pk if last else 0, basis=basis, purpose=purpose, recipient=recipient,
                paragraphs=paragraphs if status not in ("blocked", "stale", "return", "withdraw") else [],
                recipient_name=name, title=PURPOSES[purpose], text=decision.approved_body.strip(),
                source=f"方案 #{decision.pk} 第 {decision.plan_version} 版 · 记录版本 {decision.record_version}",
                instruction=decision.client_instruction, voucher=voucher, cites=cites, citation=citation,
                legal=legal if citation else None, edition=edition.pk if edition else None,
                errors=[draft_checks.COMMON + error for error in errors], warnings=warnings, disputes=disputes,
                can_review=review, locked=locked, until=today.isoformat(),
                author=submission.actor.username if submission else "", actor=last.actor.username if last else "",
                can_withdraw=status in ("submit", "approve") and (submission.actor_id == user.pk or is_lawyer(user)))


def validate(data, current):
    action = data.get("action")
    keys = {"action", "revision", "basis"}
    if action == "submit":
        keys.update(("text", "purpose", "recipient", "legal"))
        if (not legal_sources.clean(data.get("text"), 5000) or data.get("recipient") not in RECIPIENTS
                or not isinstance(data.get("purpose"), str) or data["purpose"] not in PURPOSES):
            raise AccessChanged(400, INVALID)
        if data.get("legal") is not None:
            try:
                legal_sources.validate_query(data["legal"])
            except ValueError:
                raise AccessChanged(400, INVALID) from None
    elif action not in ("approve", "return", "withdraw"):
        raise AccessChanged(400, INVALID)
    if set(data) != keys or type(data["revision"]) is not int:
        raise AccessChanged(400, INVALID)
    if data["revision"] != current["revision"] or data["basis"] != current["basis"]:
        raise AccessChanged(409, STALE)
    if current["locked"]:
        raise AccessChanged(403, "案件已锁定")
    if action in ("approve", "return") and not current["can_review"]:
        raise AccessChanged(403, "仅另一位有本案权限的律师可复核当前送审版本。")
    if action == "withdraw" and not current["can_withdraw"]:
        raise AccessChanged(403, "不能撤回此版本。")
    return action


def process(user, session, decision_id, data):
    decision, last = load(user, session, decision_id)
    current = report(user, decision, last)
    if data is None:
        check_restore()
        if not active_actor(user, session) or not matter_for_member(user, decision.matter_id):
            raise AccessChanged(404, HIDDEN)
        return current
    action = validate(data, current)
    checked = report(user, decision, last, data) if action == "submit" else current
    # 明确提交变更即停止沿用先前批准。未通过的自由文本和引文均不写入。
    if action == "submit" and checked["errors"]:
        action = "blocked"
    event = DraftReview.objects.create(
        decision=decision, actor=user, action=action, purpose=checked["purpose"], recipient=checked["recipient"],
        basis=checked["basis"], legal=checked["legal"] if action != "blocked" else None,
        valid_until=timezone.localdate(), submission=None if data["action"] == "submit" else (last.submission or last))
    record_audit(user, "document." + action, "文书内部复核状态变更", target_type="draft_review", target_id=event.pk)
    latest, saved = load(user, session, decision_id)
    final = report(user, latest, saved)
    if saved.pk != event.pk or report(user, latest, last)["basis"] != current["basis"]:
        raise AccessChanged(409, STALE)
    if action in ("submit", "approve") and final["status"] != action:
        raise AccessChanged(409, STALE)
    if action in ("approve", "return") and not is_lawyer(user):
        raise AccessChanged(403, "律师权限已变更")
    if action == "blocked":
        final["rejected"] = checked["errors"]
    return final


def document_request(user, session, decision_id, data=None):
    try:
        with transaction.atomic():
            result = process(user, session, decision_id, data)
            # 历史仅回答谁在何时处理哪一版，旧动作不能代替当前复核结论。
            history = DraftReview.objects.filter(decision_id=decision_id).select_related("actor").order_by("-pk")[:20]
            result["history"] = [dict(id=row.pk, action=row.action, submission=row.submission_id,
                                      actor=row.actor.username, time=row.created_at.isoformat()) for row in history]
            return 200, "", result
    except AccessChanged as change:
        return change.response
