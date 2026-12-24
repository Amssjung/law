import json
import re
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q

from apps.accounts.audit import record_audit
from apps.practice import evidence_review, model_gateway as gateway
from apps.practice.access import HIDDEN, matter_for_member
from apps.practice.model_access import ModelAccess, active_actor, current_materials, route
from apps.practice.model_output import model_prompt
from apps.practice.coverage import complete
from apps.practice.models import (
    FactStatement,
    MaterialPage,
    MaterialRecord,
    ModelPurpose,
    ModelSetting,
    PotentialMatter,
    SkillRun,
    SkillSuggestion,
)

SKILL_VERSION = "r2-1"
PROMPT_VERSION = "m3-prompt-2"
PURPOSES = gateway.PURPOSES
PURPOSE_LABELS = {
    ModelPurpose.FACT: "事实提取",
    ModelPurpose.TIMELINE: "时间线整理",
    ModelPurpose.EVIDENCE: "证据分析",
    ModelPurpose.STRATEGY: "策略复评",
    ModelPurpose.DRAFT: "对外草稿",
    ModelPurpose.EMBEDDING: "本地向量检索（qwen3-embedding:0.6b）",
}
DISABLED_MODEL = "模型已停用，请改用人工录入"
DISABLED_PURPOSE = "这项用途已停用，请改用人工录入"
UNAVAILABLE = "模型没有返回结果，请改用人工录入"
MISSING_QUOTE = "引文不存在"
PARTIAL_QUALITY = "引文只支持其中一部分，不能把整句标为已证实"
RELATION_UNKNOWN = {
    "contradict": "引文与结论的肯定、否定不一致，不能把该结论标为已支持",
    "partial": PARTIAL_QUALITY,
    "insufficient": "引文不足以支持该结论",
    "unrelated": "引文与该结论没有对应关系",
    "conflict": "来源相互矛盾，未合并",
}
_OPEN_DEBT = ("还欠", "尚欠", "未付", "拖欠")
_SETTLED_DEBT = ("付清", "已付", "无欠", "不欠")
_PASS_QUALITY = ("验收合格", "质量合格", "通过验收", "已验收")
_FAIL_QUALITY = ("未通过", "不合格", "未验收", "没有通过")
_NEGATION = re.compile(r"没有|并未|尚未|不能|不可|不是|并不|不同意|未|没|无(?!关)|非|否认|拒绝")
CONTRADICTION = "来源相互矛盾，未合并"
DATE_CONFLICT = "日期不一致，未合并"
NOT_SIGNING = "尚未授权签约"
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONEY_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(-)?\s*(?:(?:人民币|美元|美金|英镑|欧元|日元|港元|港币|US\$|CNY|RMB|USD|GBP|EUR|JPY|HKD|￥|¥|\$)\s*)?"
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+|[零〇一二三四五六七八九十百千两]+)"
    r"(\s*万)?(?![A-Za-z0-9])",
    re.I,
)
_AMOUNT_LABELS = {"交易金额", "发生额", "金额", "到账金额", "入账金额"}
_DIRECTION_LABELS = {"方向", "交易方向", "收支方向"}
_SERIAL_LABELS = {"银行流水号", "交易流水号", "流水号"}
_MEMO_LABELS = {"附言", "摘要", "用途", "备注", "说明", "交易摘要", "交易附言", "交易用途"}
# Match whole labels: e.g. 冻结金额 is not the transaction field 金额.
_FIELD_LABEL = re.compile(
    r"(?<![\u4e00-\u9fff])(?P<label>[\u4e00-\u9fff]{1,20}(?=\s*[:：])|"
    r"[\u4e00-\u9fff]{0,12}(?:金额|发生额|余额)|银行流水号|交易流水号|流水号|"
    r"记账日期|交易日期|交易日|币种|货币|交易方向|收支方向|方向|附言|摘要|用途|备注|说明|交易对方|对方户名|账户名|账号|日期)"
    r"\s*[:：]?\s*"
)
_MONEY_CUE = re.compile(r"金额|发生额|万|元|美元|美金|人民币|英镑|欧元|日元|港币|港元|USD|US\$|CNY|RMB|GBP|EUR|JPY|HKD|￥|¥", re.I)
_CURRENCY_PATTERNS = (
    (re.compile(r"英镑|GBP", re.I), "GBP"),
    (re.compile(r"美元|美金|USD|US\$", re.I), "USD"),
    (re.compile(r"欧元|EUR", re.I), "EUR"),
    (re.compile(r"港币|港元|HKD", re.I), "HKD"),
    (re.compile(r"日元|JPY", re.I), "JPY"),
    (re.compile(r"人民币|CNY|RMB|￥|¥|(?<![\u4e00-\u9fffA-Za-z])元|(?<=[零〇一二三四五六七八九十百千万亿两])元", re.I), "CNY"),
)
_CURRENCY_TOKENS = {
    "USD": "USD",
    "US$": "USD",
    "GBP": "GBP",
    "EUR": "EUR",
    "HKD": "HKD",
    "JPY": "JPY",
    "CNY": "CNY",
    "RMB": "CNY",
    "美元": "USD",
    "美金": "USD",
    "英镑": "GBP",
    "欧元": "EUR",
    "日元": "JPY",
    "港币": "HKD",
    "港元": "HKD",
    "人民币": "CNY",
    "元": "CNY",
}
CURRENCY_CONFLICT = "模型给出的币种与原文不一致，请人工核对"
CURRENCY_DECLARED = "币种声明与金额单位不一致，请人工核对"
AMOUNT_BASIS = "引文没有金额依据，请人工核对"
AMOUNT_CONFLICT = "模型金额与原文不一致，请人工核对"
DIRECTION_CONFLICT = "模型方向与原文不一致，请人工核对"
CURRENCY_UNCLEAR = "币种不明确，请人工核对"
CURRENCY_UNSUPPORTED = "不支持的币种，请人工核对"
TRANSACTION_UNCLEAR = "无法确认流水号、日期、金额、币种和方向属于同一笔交易，请人工核对"
SERIAL_DIRECTION = "同一流水号的收支方向不一致，请人工核对"
SERIAL_CURRENCY = "同一流水号的币种不一致，请人工核对"
SERIAL_DATE = "同一流水号的记账日期不一致，请人工核对"
SERIAL_INCOMPLETE = "流水号无法完整识别，请人工核对"
_DATE_TOKEN = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日")
SKILL_KIND = {
    ModelPurpose.FACT: "fact",
    ModelPurpose.TIMELINE: "event",
    ModelPurpose.EVIDENCE: "evidence",
    ModelPurpose.STRATEGY: "strategy",
}
RETENTION_LABELS = {
    ModelPurpose.SUGGESTION: "只保留建议，不保留模型输入",
    ModelPurpose.METRICS: "只保留运行次数，不保留案件、调用人、材料和页码",
}


def capability_for(user) -> dict:
    backend = settings.MODEL_BACKEND
    setting = ensure_model_setting(user.firm)
    purposes = []
    for purpose in PURPOSES:
        policy = ensure_purpose(user.firm, purpose)
        enabled = backend in {"fixture", "ollama"} and policy.enabled and policy.retention in gateway.RETENTIONS
        selected = route(policy, setting)
        if backend == "ollama" and (not gateway.local_endpoint() or not gateway.local_name(selected["name"])):
            enabled = False
        if backend == "off":
            reason = DISABLED_MODEL
        elif not policy.enabled:
            reason = DISABLED_PURPOSE
        elif not enabled:
            reason = gateway.MANUAL
        else:
            reason = ""
        purposes.append(
            {
                "purpose": purpose,
                "label": PURPOSE_LABELS[purpose],
                "enabled": enabled,
                "reason": reason,
                "model": selected["name"] if backend == "ollama" else "",
                "pinned": bool(selected["digest"]) and backend == "ollama",
                "retention": retention_label(policy.retention),
            }
        )
    return {
        "backend": backend,
        "simulated": backend == "fixture",
        "label": "模拟结果" if backend == "fixture" else ("模型已停用" if backend == "off" else "所内模型"),
        "allowed_model": setting.allowed_model or settings.OLLAMA_MODEL,
        "model_configured": bool(setting.allowed_model),
        "purposes": purposes,
    }


def purpose_rows(user) -> list[dict]:
    rows = []
    for purpose in (*PURPOSES, ModelPurpose.EMBEDDING):
        policy = ensure_purpose(user.firm, purpose)
        rows.append(
            {
                "purpose": purpose,
                "label": PURPOSE_LABELS[purpose],
                "enabled": policy.enabled,
                "retention": retention_label(policy.retention),
                "pinned_model": policy.pinned_model,
                "pinned_digest": policy.pinned_digest,
                "revision": policy.route_revision,
                "retention_code": policy.retention if policy.retention in RETENTION_LABELS else ModelPurpose.SUGGESTION,
                "runs": SkillRun.objects.filter(firm_id=user.firm_id, skill=purpose).count(),
            }
        )
    return rows


@transaction.atomic
def set_purpose(user, purpose: str, enabled: bool):
    if purpose not in (*PURPOSES, ModelPurpose.EMBEDDING):
        return False
    row = ensure_purpose(user.firm, purpose)
    policy = ModelPurpose.objects.select_for_update().get(pk=row.pk)
    if policy.enabled != enabled:
        policy.enabled = enabled
        policy.route_revision += 1
        policy.save(update_fields=["enabled", "route_revision"])
    record_audit(user, "model.purpose", "调整模型用途")
    return True


def set_retention(user, purpose: str, retention: str) -> bool:
    if purpose not in PURPOSES or retention not in RETENTION_LABELS:
        return False
    policy = ensure_purpose(user.firm, purpose)
    policy.retention = retention
    policy.save(update_fields=["retention"])
    record_audit(user, "model.retention", "调整了留存限制")
    return True


@transaction.atomic
def set_allowed_model(user, name: str) -> bool:
    cleaned = name.strip()
    if cleaned and not gateway.local_name(cleaned):
        return False
    setting, _ = ModelSetting.objects.select_for_update().get_or_create(firm=user.firm)
    if setting.allowed_model == cleaned:
        return True
    setting.allowed_model = cleaned
    setting.route_revision += 1
    setting.save(update_fields=["allowed_model", "route_revision"])
    record_audit(user, "model.allowed", "调整了允许的模型")
    return True


def set_route(user, purpose, name, digest, revision):
    from apps.accounts.roles import ADMIN

    if purpose not in PURPOSES or not user.groups.filter(name=ADMIN).exists():
        return False
    if name or digest:
        if not gateway.confirm_local(name, digest):
            return False
    with transaction.atomic():
        policy = ModelPurpose.objects.select_for_update().filter(firm=user.firm, purpose=purpose).first()
        if (not policy or str(policy.route_revision) != revision or not active_actor(user, None)
                or not user.groups.filter(name=ADMIN).exists()):
            return False
        if (policy.pinned_model, policy.pinned_digest) == (name, digest):
            return True
        policy.pinned_model, policy.pinned_digest = name, digest
        policy.route_revision += 1
        policy.save(update_fields=["pinned_model", "pinned_digest", "route_revision"])
        summary = f"{PURPOSE_LABELS[purpose]}固定本地模型 {name} {digest}" if name else f"{PURPOSE_LABELS[purpose]}恢复默认模型"
        record_audit(user, "model.route", summary, target_type="model_purpose", target_id=policy.pk)
        return True


def retention_label(value: str) -> str:
    return RETENTION_LABELS.get(value, "留存策略未知，已停用模型处理")


def ensure_purpose(firm, purpose: str) -> ModelPurpose:
    policy, _created = ModelPurpose.objects.get_or_create(
        firm=firm,
        purpose=purpose,
        defaults={"enabled": False, "retention": ModelPurpose.METRICS} if purpose == ModelPurpose.EMBEDDING
        else {"enabled": True, "retention": ModelPurpose.SUGGESTION},
    )
    return policy


def ensure_model_setting(firm) -> ModelSetting:
    setting, _created = ModelSetting.objects.get_or_create(firm=firm, defaults={"allowed_model": ""})
    return setting


def run_skill(user, matter_id: int, payload: dict, *, session=None):
    if not active_actor(user, session):
        return 404, HIDDEN, None
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未立案不能运行技能", None
    from apps.practice.fulfillment import locked_write_block

    blocked = locked_write_block(matter)
    if blocked is not None:
        return blocked
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    skill = str(payload.get("skill") or "")
    if skill not in {ModelPurpose.FACT, ModelPurpose.TIMELINE, ModelPurpose.EVIDENCE, ModelPurpose.STRATEGY}:
        return 400, "请选择一项技能", None
    policy = ensure_purpose(matter.firm, skill)
    keep_links = policy.retention == ModelPurpose.SUGGESTION
    backend = settings.MODEL_BACKEND
    material = None
    page_number = _positive_int(payload.get("source_page"))
    if payload.get("source_material_id") not in (None, ""):
        material = _held_material(matter, payload.get("source_material_id"))
        if material is None:
            return 404, HIDDEN, None
    if (backend not in {"fixture", "ollama"} or not policy.enabled
            or policy.retention not in gateway.RETENTIONS):
        reason = DISABLED_MODEL if backend == "off" else (DISABLED_PURPOSE if not policy.enabled else gateway.MANUAL)
        run = _save_run(user, matter, skill, backend, SkillRun.DISABLED, False, material, page_number, keep_links)
        return 200, "", _run_payload(run, [], reason)
    access = ModelAccess(user, session, matter, policy, ensure_model_setting(matter.firm))
    pages, page_error = _pages_for(matter, material, page_number, skill)
    if page_error is not None:
        return page_error
    claim = str(payload.get("claim") or "")
    instruction = str(payload.get("client_instruction") or "")
    simulated = backend == "fixture"
    failed = False
    reason = ""
    try:
        if simulated:
            drafts = _fixture_drafts(skill, pages, claim, instruction)
        else:
            prompt = model_prompt(skill, [(p.page_number, p.text or "") for p in pages], claim, instruction)
            request = gateway.ModelRequest(skill, "case", policy.retention, access.model, prompt, digest=access.digest)
            result = gateway.invoke(request, lambda: access.check_pages(pages))
            drafts, failed = _model_drafts(skill, pages, claim, instruction, result.text)
            if failed:
                reason = gateway.MANUAL if result.status == "blocked" else UNAVAILABLE

        # 推理不占用数据库事务。仅在写入前锁定并复查当前权限、版本和留存策略。
        with transaction.atomic():
            from apps.practice.fulfillment import lock_for_write

            blocked = lock_for_write(matter)
            if blocked:
                return blocked
            access.check_pages(pages, lock=True)
            keep_links = access.retention == ModelPurpose.SUGGESTION
            status = SkillRun.UNAVAILABLE if failed else SkillRun.COMPLETED
            run = _save_run(user, matter, skill, backend, status, simulated, material, page_number, keep_links,
                            access=access if keep_links and not simulated else None)
            if failed:
                return 200, "", _run_payload(run, [], reason)
            saved = [_store_suggestion(run, matter, item) for item in drafts] if keep_links else []
            record_audit(user, "skill.run", "生成了候选建议", target_type="skill_run", target_id=run.id,
                         firm=matter.firm, anonymous=not keep_links)
            payload_out = _run_payload(run, saved, "")
            if not keep_links:
                payload_out["suggestions"] = [_ephemeral_payload(item) for item in drafts]
                payload_out["retention"] = retention_label(access.retention)
            return 200, "", payload_out
    except gateway.AccessChanged as change:
        return change.response


def list_suggestions(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    rows = _visible_suggestions(matter).select_related("material")
    return 200, "", {"results": [_suggestion_payload(row) for row in rows]}


def _visible_suggestions(matter):
    return SkillSuggestion.objects.filter(matter=matter).filter(
        Q(material__isnull=True) | Q(material__in=current_materials(matter))
    )


def accept_suggestion(user, suggestion_id: int, *, session=None):
    suggestion = SkillSuggestion.objects.select_related("matter", "material").filter(pk=suggestion_id).first()
    if suggestion is None or matter_for_member(user, suggestion.matter_id) is None:
        return 404, HIDDEN, None
    if not _visible_suggestions(suggestion.matter).filter(pk=suggestion.pk).exists():
        return 404, HIDDEN, None
    if suggestion.status == SkillSuggestion.REFUSED:
        return 400, "这条建议没有通过引文核对，不能采纳", None
    if suggestion.status == SkillSuggestion.ACCEPTED:
        return 409, "这条建议已经采纳", None
    if suggestion.kind == "strategy":
        return 400, "策略建议不能直接变成已确认的决定", None
    if suggestion.kind == "evidence":
        return 400, "证据建议不能直接写入正式关联，请在证据关联里确认", None
    with transaction.atomic():
        from apps.practice.fulfillment import lock_for_write

        blocked = lock_for_write(suggestion.matter)
        if blocked:
            return blocked
        current = SkillSuggestion.objects.select_for_update().get(pk=suggestion.id)
        if current.status != SkillSuggestion.PROPOSED:
            return 409, "这条建议已经采纳", None
        if (not active_actor(user, session) or matter_for_member(user, current.matter_id) is None
                or not _visible_suggestions(current.matter).filter(pk=current.pk).exists()):
            return 404, HIDDEN, None
        if current.material_id and (current.material_version != current.material.version_number
                                    or not quote_on_page(_page_text_for_suggestion(current), current.support_quote)):
            return 409, "来源已变更，请重新核对", None
        if not ModelPurpose.objects.filter(firm_id=user.firm_id, purpose=current.run.skill, enabled=True,
                                           retention__in=gateway.RETENTIONS).exists():
            return 403, "模型用途授权已变更，请人工核对", None
        if current.relation == "contradict" or current.supports is False:
            return 400, "引文与结论不一致，请人工核对", None
        blocked = _block_accept(current)
        if blocked is not None:
            return 400, blocked, None
        fact = FactStatement.objects.create(
            matter_id=current.matter_id, accepted_from=current,
            body=current.candidate or current.support_quote,
            amount=current.amount,
            currency=_currency_token(current.currency),
            kind=FactStatement.CLIENT_CLAIM if "客户陈述" in (current.candidate or "") else FactStatement.OBSERVED,
            status=FactStatement.OPEN,
            attribution=FactStatement.UNVERIFIED,
            direction=current.direction,
            source_material_id=current.material_id,
            source_page=current.page_number,
            occurred_on=current.occurred_on,
            created_by=user,
        )
        from apps.practice.ledger import attach_transaction

        attach_transaction(fact, current.support_quote or "")
        current.status = SkillSuggestion.ACCEPTED
        current.save(update_fields=["status"])
    from apps.practice.materials import _fact_payload

    return 200, "", {"suggestion": _suggestion_payload(current), "fact": _fact_payload(fact), "evidence_id": None}


def build_fact_prompt(page_text: str, page_number: int) -> str:
    return model_prompt(ModelPurpose.FACT, [(page_number, page_text)])


def quote_on_page(page_text: str, quote: str) -> bool:
    cleaned = quote.strip()
    return bool(cleaned) and cleaned in page_text


def classify_support(candidate: str, source: str, claim: str = "") -> str:
    subject = (candidate or "").strip() or (claim or "").strip()
    if not subject or not (source or "").strip():
        return "insufficient"
    same_as_claim = bool((claim or "").strip()) and subject == claim.strip()
    parts = evidence_review.clauses(subject) if same_as_claim else []
    if len(parts) > 1:
        relations = [classify_support(part, source) for part in parts]
        if all(item == "support" for item in relations):
            return "support"
        if any(item in {"support", "partial"} for item in relations):
            return "partial"
        if any(item == "contradict" for item in relations):
            return "contradict"
    focus = _focus_line(source, subject)
    if _poles_conflict(subject, focus):
        return "contradict"
    if _negative(subject) != _negative(focus) and len(_common(subject, focus)) >= 2:
        return "contradict"
    left, right = _core(subject), _core(focus)
    if left and right and left in right:
        return "support"
    if len(_common(subject, focus)) >= 2:
        return "partial"
    if _common(subject, focus):
        return "insufficient"
    return "unrelated"


def states_settled_debt(text: str) -> bool:
    if any(flag in (text or "") for flag in _SETTLED_DEBT):
        return True
    return bool(re.search(r"(?<![未不])结清", text or ""))


def unsupported_parts(claim: str, source: str) -> list[str]:
    parts = evidence_review.clauses(claim or "")
    if len(parts) < 2:
        return []
    return [part for part in parts if classify_support(part, source) not in {"support", "partial"}]


def negotiation_only(instruction: str) -> bool:
    compact = re.sub(r"[\s。！？，、.!?]", "", instruction or "")
    return compact == "可以谈"


def _fixture_drafts(skill: str, pages: list[MaterialPage], claim: str, instruction: str) -> list[dict]:
    if skill == ModelPurpose.FACT:
        return [item for page in pages for item in propose_page(page)]
    if skill == ModelPurpose.TIMELINE:
        return timeline_from_pages(pages)
    if skill == ModelPurpose.EVIDENCE:
        return [analyze_claim(pages[0], claim)] if pages else [_refused(MISSING_QUOTE, "evidence")]
    return [strategy_suggestion(instruction)]


def propose_page(page: MaterialPage) -> list[dict]:
    text = page.text or ""
    found = []
    if "已付清" in text and "无欠款" in text:
        found.append(
            _item(
                page,
                "原文记载已付清、无欠款",
                _line_containing(text, "已付清"),
                "这句不能改写成尚欠款项",
                "人工核对原文",
                direction="",
            )
        )
    elif "八十万" in text and "还欠" in text:
        found.append(
            _item(
                page,
                "客户陈述对方尚欠八十万",
                _line_containing(text, "八十万"),
                "这是客户陈述，未附到账凭证" if "未附" in text else "这是客户陈述",
                "核对流水后再判断归属",
                amount=Decimal("800000.00"),
                currency=_page_currency(text),
            )
        )
    for row in transactions_on_page(text):
        if row["direction"] == "income":
            candidate, unknown, step = (
                "原文记载一笔收入",
                "附言未指明对应项目，归属待核",
                "确认这笔收入是否属于本案后再核对余额",
            )
        elif row["direction"] == "expense":
            candidate, unknown, step = (
                "原文记载一笔支出",
                "支出不能记成收入",
                "核对这笔支出的项目",
            )
        else:
            candidate, unknown, step = ("原文有一笔金额", "", "请改用人工核对")
        item = _item(
            page,
            candidate,
            row["quote"],
            unknown,
            step,
            amount=row["amount"],
            currency=row["currency"],
            direction=row["direction"],
            occurred_on=row["occurred_on"],
        )
        if row["ambiguous"]:
            item = _mark_review(item, row["reason"] or TRANSACTION_UNCLEAR)
        found.append(item)
    if "尚未交付" in text:
        found.append(
            _item(
                page,
                "原文记载第二批货物尚未交付",
                _line_containing(text, "尚未交付"),
                "",
                "与签收记录对照，不要合并成已交付",
            )
        )
    elif "已收到" in text and "货物" in text:
        unknown = "签收记载不能认定质量验收"
        if "未记载" in text:
            unknown = "签收人授权未记载。签收记载不能认定质量验收"
        found.append(
            _item(
                page,
                "原文记载已收到货物",
                _line_containing(text, "已收到"),
                unknown,
                "核对收货授权，质量验收另找依据",
            )
        )
    verified = []
    for item in found:
        if item["support_quote"] and quote_on_page(text, item["support_quote"]):
            verified.append(_review_if_money_is_incomplete(item))
        else:
            verified.append(_refused(MISSING_QUOTE, "fact", page))
    return verified


def analyze_claim(page: MaterialPage, claim: str) -> dict:
    text = page.text or ""
    claim = claim.strip()
    if not claim:
        return _refused("请填写待核对的主张", "evidence", page)
    quote = _quote_for_claim(text, claim)
    if not quote or not quote_on_page(text, quote):
        return _refused(MISSING_QUOTE, "evidence", page)
    relation = classify_support(claim, text, claim)
    missing = unsupported_parts(claim, text) if relation == "partial" else []
    partial_unknown = RELATION_UNKNOWN["partial"]
    if missing:
        partial_unknown = f"{partial_unknown}。未得到支持的部分：{'、'.join(missing)}"
    if relation == "support":
        review = evidence_review.inspect(claim, quote, text)
        if review.hold:
            return _refused(review.message, "evidence", page)
        return _item(
            page,
            claim,
            quote,
            "",
            "请律师确认是否采纳",
            kind="evidence",
            support_scope="other",
            supports=True,
            relation=relation,
        )
    return _item(
        page,
        "引文只支持其中一部分，不能把整句标为已证实" if relation == "partial" else claim,
        quote,
        partial_unknown if relation == "partial" else RELATION_UNKNOWN.get(relation, RELATION_UNKNOWN["insufficient"]),
        "请律师核对证据关系",
        kind="evidence",
        support_scope="other",
        supports=False,
        relation=relation,
    )


def timeline_from_pages(pages: list[MaterialPage]) -> list[dict]:
    events = []
    for page in pages:
        for item in propose_page(page):
            if item["status"] != SkillSuggestion.PROPOSED:
                events.append(item)
                continue
            item = dict(item)
            item["kind"] = "event"
            item["occurred_on"] = _first_date(page.text or "")
            events.append(item)
    delivered = [item for item in events if "已收到" in item.get("support_quote", "") or "已收到" in item.get("candidate", "")]
    undelivered = [item for item in events if "尚未交付" in item.get("support_quote", "") or "尚未交付" in item.get("candidate", "")]
    if delivered and undelivered:
        for item in delivered + undelivered:
            item["unknown"] = _join_unknown(item.get("unknown", ""), CONTRADICTION)
    dates = {item.get("occurred_on") for item in events if item.get("occurred_on")}
    shared = [item for item in events if "第二批" in item.get("support_quote", "") or "第二批" in item.get("candidate", "")]
    if len(dates) > 1 and len(shared) > 1:
        for item in shared:
            item["unknown"] = _join_unknown(item.get("unknown", ""), DATE_CONFLICT)
    return events


def strategy_suggestion(instruction: str) -> dict:
    text = instruction.strip()
    if negotiation_only(text):
        return {
            "kind": "strategy",
            "candidate": "客户表示可以谈",
            "support_quote": text,
            "unknown": NOT_SIGNING,
            "next_step": "继续按原方案办理",
            "amount": None,
            "direction": "",
            "support_scope": "",
            "supports": None,
            "status": SkillSuggestion.PROPOSED,
            "refusal": "",
            "page": None,
        }
    return {
        "kind": "strategy",
        "candidate": "需律师确认这段客户指示是否改变方案",
        "support_quote": text,
        "unknown": "",
        "next_step": "核对授权后再决定",
        "amount": None,
        "direction": "",
        "support_scope": "",
        "supports": None,
        "status": SkillSuggestion.PROPOSED if text else SkillSuggestion.REFUSED,
        "refusal": "" if text else "请填写客户指示",
        "page": None,
    }


def external_source(approved_body: str, client_instruction: str) -> str:
    return f"对外说明：{approved_body.strip()}\n客户指示：{client_instruction.strip()}"


def fixture_draft(source: str) -> str:
    body = ""
    for line in source.splitlines():
        if line.startswith("对外说明："):
            body = line.removeprefix("对外说明：").strip()
    if not body:
        return ""
    return f"协议要点：{body}"


def _asserts_completion(candidate, quote):
    # AI-0 反例。仅拦截明确的时态跳变，其余候选仍须由人核实。
    planned = re.search(r"预计|拟于|计划|将(?:于|按|在|予以)|若.+则|如果", quote)
    completed = r"已(?:经)?(?:完成|赔偿|支付|交付|履行|结清|到账|退还)"
    return bool(planned and re.search(completed, candidate) and not re.search(completed, quote))


def _model_drafts(skill, pages, claim, instruction, raw):
    kind = SKILL_KIND[skill]
    if not raw:
        return [], True
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return [_refused(MISSING_QUOTE, kind, pages[0] if pages else None)], False
    suggestions = parsed.get("suggestions") if isinstance(parsed, dict) else None
    if not isinstance(suggestions, list):
        return [_refused(MISSING_QUOTE, kind, pages[0] if pages else None)], False
    drafts = []
    for item in suggestions:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "")
        candidate = str(item.get("candidate") or "")
        unknown = str(item.get("unknown") or "")
        supports = item.get("supports")
        relation = ""
        if kind == "evidence":
            judged = (claim or "").strip() or candidate
            source = quote or (pages[0].text if pages else "")
            relation = classify_support(judged, source, judged)
            if relation != "support":
                supports = False
                note = RELATION_UNKNOWN.get(relation, RELATION_UNKNOWN["insufficient"])
                missing = unsupported_parts(judged, source)
                if missing:
                    note = f"{note}。未得到支持的部分：{'、'.join(missing)}"
                unknown = _join_unknown(unknown, note)
        elif kind == "fact":
            relation = classify_support(candidate, quote)
            if relation == "contradict":
                supports = False
                unknown = _join_unknown(unknown, RELATION_UNKNOWN["contradict"])
        if skill == ModelPurpose.STRATEGY:
            if not quote_on_page(instruction, quote) or (
                negotiation_only(instruction) and (
                    item.get("signing_authorized") or re.search(r"(?:可以|同意|批准|已授权|允许)签(?:约|字|署)", candidate)
                )
            ):
                drafts.append(_refused("客户指示不足以支持该建议，请人工核对", kind))
                continue
            drafts.append(
                _item(
                    None,
                    candidate,
                    quote,
                    unknown,
                    str(item.get("next_step") or "请律师确认"),
                    kind=kind,
                )
            )
            continue
        sources = pages
        if kind == "event" and "source" in item:
            source = _positive_int(item["source"])
            sources = pages[source - 1:source] if source and source <= len(pages) else []
        page = _page_for_quote(sources, quote, item.get("page") or item.get("page_number"))
        if page is None:
            drafts.append(_refused(MISSING_QUOTE, kind, _cited_page(pages, item.get("page") or item.get("page_number"))))
            continue
        if kind in {"fact", "event"} or (kind == "evidence" and supports is True):
            statements = [candidate]
            if kind == "evidence" and claim and claim != candidate:
                statements.append(claim)
            for statement in statements:
                review = evidence_review.inspect(statement, quote, page.text)
                if review.hold:
                    break
                if review.message:
                    unknown = _join_unknown(unknown, review.message)
            if review.hold:
                # 已判为反证的事实保留原句和矛盾标记，采纳时先复查版本，再阻止写入。
                if review.code == "negation" and kind == "fact" and relation == "contradict":
                    unknown = _join_unknown(unknown, review.message)
                else:
                    reason = review.message
                    if review.code in {"condition", "future"} and _asserts_completion(candidate, quote):
                        reason = "引文仅有计划或条件，不能据此确认已履行。" + reason
                    drafts.append(_refused(reason, kind, page))
                    continue
        if kind in {"fact", "event"} and _asserts_completion(candidate, quote):
            drafts.append(_refused("引文仅有计划或条件，不能据此确认已履行，请人工核对", kind, page))
            continue
        occurred = ""
        if kind == "event":
            raw_date = str(item.get("occurred_on") or "")
            occurred = raw_date or _first_date(quote)
            if occurred and (occurred not in quote or _stored_date(occurred) is None):
                drafts.append(_refused("引文无法核实事件日期，请人工核对", kind, page))
                continue
        if kind == "fact":
            drafts.append(
                _fact_from_model(
                    page,
                    candidate,
                    quote,
                    unknown,
                    str(item.get("next_step") or "请律师确认"),
                    item,
                    support_scope=str(item.get("support_scope") or ""),
                    supports=supports,
                    relation=relation,
                    occurred_on=occurred,
                )
            )
            continue
        drafts.append(
            _item(
                page,
                candidate,
                quote,
                unknown,
                str(item.get("next_step") or "请律师确认"),
                kind=kind,
                support_scope=str(item.get("support_scope") or ""),
                supports=supports,
                relation=relation,
                occurred_on=occurred,
            )
        )
    return drafts, False


def _item(
    page: MaterialPage | None,
    candidate: str,
    quote: str,
    unknown: str,
    next_step: str,
    *,
    amount=None,
    currency: str = "",
    direction: str = "",
    kind: str = "fact",
    support_scope: str = "",
    supports=None,
    relation: str = "",
    occurred_on: str = "",
) -> dict:
    return {
        "kind": kind,
        "candidate": candidate,
        "support_quote": quote,
        "unknown": unknown,
        "next_step": next_step,
        "amount": amount,
        "currency": _currency_token(currency),
        "direction": direction,
        "support_scope": support_scope,
        "supports": supports,
        "relation": relation,
        "status": SkillSuggestion.PROPOSED,
        "refusal": "",
        "page": page,
        "occurred_on": occurred_on,
    }


def _refused(reason: str, kind: str, page: MaterialPage | None = None) -> dict:
    return {
        "kind": kind,
        "candidate": "",
        "support_quote": "",
        "unknown": "",
        "next_step": "请改用人工核对",
        "amount": None,
        "direction": "",
        "support_scope": "",
        "supports": None,
        "relation": "",
        "status": SkillSuggestion.REFUSED,
        "refusal": reason,
        "page": page,
        "occurred_on": "",
    }


def _store_suggestion(run: SkillRun, matter, item: dict) -> SkillSuggestion:
    page = item.get("page")
    material = page.material if isinstance(page, MaterialPage) else None
    return SkillSuggestion.objects.create(
        run=run,
        matter=matter,
        kind=item["kind"],
        candidate=item.get("candidate") or "",
        material=material,
        material_version=material.version_number if material is not None else None,
        page_number=page.page_number if isinstance(page, MaterialPage) else None,
        occurred_on=_stored_date(item.get("occurred_on")),
        support_quote=item.get("support_quote") or "",
        unknown=item.get("unknown") or "",
        next_step=item.get("next_step") or "",
        amount=item.get("amount"),
        currency=_currency_token(item.get("currency")),
        direction=item.get("direction") or "",
        support_scope=item.get("support_scope") or "",
        relation=item.get("relation") or "",
        supports=item.get("supports"),
        status=item.get("status") or SkillSuggestion.PROPOSED,
        refusal=item.get("refusal") or "",
    )


def _save_run(user, matter, skill, backend, status, simulated, material, page_number, keep_links=True, *, access=None) -> SkillRun:
    return SkillRun.objects.create(
        firm_id=matter.firm_id,
        matter=matter if keep_links else None,
        requested_by=user if keep_links else None,
        skill=skill,
        skill_version=SKILL_VERSION,
        prompt_version=PROMPT_VERSION,
        routed_model=access.model if access else "", routed_digest=access.digest if access else "",
        backend=backend,
        status=status,
        simulated=simulated,
        material=material if keep_links else None,
        page_number=page_number if keep_links else None,
    )


def _run_payload(run: SkillRun, suggestions: list[SkillSuggestion], reason: str) -> dict:
    return {
        "run_id": run.id,
        "skill": run.skill,
        "status": run.status,
        "simulated": run.simulated,
        "backend": run.backend,
        "skill_version": run.skill_version,
        "prompt_version": run.prompt_version,
        "reason": reason,
        "label": "模拟结果" if run.simulated else "",
        "suggestions": [_suggestion_payload(row) for row in suggestions],
    }


def _suggestion_payload(row: SkillSuggestion) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "candidate": row.candidate,
        "material_id": row.material_id,
        "material_version": row.material_version,
        "page_number": row.page_number,
        "occurred_on": row.occurred_on.isoformat() if row.occurred_on else None,
        "support_quote": row.support_quote,
        "unknown": row.unknown,
        "next_step": row.next_step,
        "amount": format(row.amount, "f") if row.amount is not None else None,
        "currency": row.currency or "",
        "direction": row.direction,
        "support_scope": row.support_scope,
        "relation": row.relation,
        "supports": row.supports,
        "status": row.status,
        "refusal": row.refusal,
        "record_version": row.record_version,
    }


def _pages_for(matter, material, page_number, skill):
    if skill in {ModelPurpose.FACT, ModelPurpose.EVIDENCE}:
        if material is None or page_number is None:
            return None, (400, "请指定材料和页码", None)
        page = MaterialPage.objects.select_related("material").filter(material=material, page_number=page_number).first()
        if page is None:
            if material.parse_status in {"", MaterialRecord.PARSE_PENDING}:
                return None, (400, "来源页还没有解析完成，不能生成建议", None)
            return None, (400, "这份材料没有这一页，不能生成建议", None)
        if page.status != MaterialPage.EXTRACTED:
            return None, (400, "来源页待核，请先查阅原件", None)
        return [page], None
    if skill == ModelPurpose.TIMELINE:
        pages = list(
            MaterialPage.objects.select_related("material").filter(
                material__in=current_materials(matter),
            ).order_by("material_id", "page_number")
        )
        if not pages:
            return None, (400, "还没有解析完成的页面", None)
        if not complete(current_materials(matter), pages):
            return None, (400, "材料存在未读或待核页面，请先核对覆盖清单", None)
        return pages, None
    return [], None


def _held_material(matter, raw_id):
    material_id = _positive_int(raw_id)
    if material_id is None:
        return None
    return current_materials(matter).filter(pk=material_id).first()


def _positive_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    return None


def _line_containing(text: str, needle: str) -> str:
    for line in text.splitlines():
        if needle in line:
            return line.strip()
    return ""


def _normalize_money_text(line: str) -> str:
    return (
        (line or "")
        .replace("，", ",")
        .replace("．", ".")
        .replace("−", "-")
        .replace("－", "-")
        .replace("／", "/")
    )


def _parse_money(line: str) -> Decimal | None:
    return _explicit_amount(line)


def _line_fields(line: str) -> list[tuple[str, str]]:
    """Keep narrative text separate from labeled fields, without changing the source quote."""
    fields = []
    label, start = "", 0
    for match in _FIELD_LABEL.finditer(line):
        value = line[start : match.start()].strip()
        if label or value:
            fields.append((label, value))
        label, start = match["label"], match.end()
        if label in _MEMO_LABELS:
            # Free text may itself quote a direction, currency or bank reference.
            break
        if label == "原话" or re.fullmatch(r"第[零〇一二三四五六七八九十百千两]+笔", label):
            label = ""
    fields.append((label, line[start:].strip()))
    return fields


def _transaction_amount_sources(line: str) -> list[str]:
    return [
        value
        for label, value in _line_fields(line)
        if label in _AMOUNT_LABELS or (not label and _MONEY_CUE.search(value))
    ]


def _token_amount(match) -> Decimal | None:
    raw = match.group(2)
    wan = bool(match.group(3))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+", raw):
        number = Decimal(raw.replace(",", ""))
    elif wan and raw and all(char in _CN_DIGITS or char in _CN_UNITS for char in raw):
        parsed = _cn_int(raw)
        if parsed < 0:
            return None
        number = Decimal(parsed)
    else:
        return None
    if wan:
        number *= Decimal("10000")
    sign = -1 if match.group(1) == "-" else 1
    return (sign * number).quantize(Decimal("0.01"))


def _money_tokens(text: str) -> list[Decimal]:
    values = []
    for match in _MONEY_TOKEN.finditer(text or ""):
        number = _token_amount(match)
        if number is not None:
            values.append(number)
    return values


def _money_values(line: str) -> list[Decimal]:
    values = []
    for part in line.splitlines():
        for source in _transaction_amount_sources(_normalize_money_text(part)):
            values.extend(_money_tokens(_DATE_TOKEN.sub(" ", source)))
    return values


def _explicit_amount(line: str) -> Decimal | None:
    values = _money_values(line)
    if len(values) == 1:
        return values[0]
    return None


def _currency_token(value) -> str:
    text = str(value or "").strip()
    if text in _CURRENCY_TOKENS:
        return _CURRENCY_TOKENS[text]
    return _CURRENCY_TOKENS.get(text.upper(), "")


def _codes_in(text: str) -> list[str]:
    found = []
    for pattern, code in _CURRENCY_PATTERNS:
        if pattern.search(text or "") and code not in found:
            found.append(code)
    return found


def _currency_around(lines: list[str], index: int) -> str:
    currency, _problem = _currency_decision(lines, [], index)
    return currency


def _page_currency(text: str) -> str:
    lines = (text or "").splitlines() or [text or ""]
    currency, _problem = _currency_decision(lines, [], None)
    return currency


def _currency_for_quote(page_text: str, quote: str) -> str:
    lines = (page_text or "").splitlines() or [page_text or ""]
    needle = (quote or "").strip()
    if not needle:
        return ""
    for index, line in enumerate(lines):
        if needle in line:
            return _currency_around(lines, index)
    return ""


_BARE_AMOUNT = re.compile(r"^(-?)\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+)$")


def _amount_on_line(lines: list[str], index: int) -> Decimal | None:
    found = _explicit_amount(lines[index])
    if found is not None:
        return found
    normalized = _normalize_money_text(lines[index]).strip()
    if not normalized or DATE_RE.search(normalized):
        return None
    match = _BARE_AMOUNT.fullmatch(normalized)
    if match is None or not _adjacent_currency(lines, index):
        return None
    sign = -1 if match.group(1) == "-" else 1
    return (sign * Decimal(match.group(2).replace(",", ""))).quantize(Decimal("0.01"))


def _adjacent_currency(lines: list[str], index: int) -> str:
    found = []
    for neighbor in (index - 1, index + 1):
        if not 0 <= neighbor < len(lines):
            continue
        stripped = lines[neighbor].strip()
        declarative = re.fullmatch(r"(币种|货币)\s*[:：]\s*\S+", stripped) or re.fullmatch(
            r"(USD|US\$|CNY|RMB|GBP|EUR|JPY|HKD|美元|美金|人民币|英镑|欧元|日元|港币|港元)",
            stripped,
            re.I,
        )
        if not declarative:
            continue
        for code in _codes_in(stripped):
            if code not in found:
                found.append(code)
    if len(found) == 1:
        return found[0]
    return ""


def _only_money(text: str) -> tuple[str, Decimal | None, str]:
    lines = (text or "").splitlines() or [text or ""]
    hits = []
    for index, line in enumerate(lines):
        amount = _amount_on_line(lines, index)
        if amount is None:
            continue
        hits.append((line.strip(), amount, _currency_around(lines, index)))
    if len(hits) == 1:
        return hits[0]
    return "", None, ""


def _bare_amount_text(line: str) -> bool:
    return _BARE_AMOUNT.fullmatch(_normalize_money_text(line).strip()) is not None


def _field_kinds(line: str) -> set[str]:
    kinds = set()
    labels = {label for label, value in _line_fields(line) if not value.startswith("均为")}
    if labels & _DIRECTION_LABELS or _directions_in(line):
        kinds.add("direction")
    if labels & _AMOUNT_LABELS or _money_values(line) or _bare_amount_text(line):
        kinds.add("amount")
    if labels & _SERIAL_LABELS:
        kinds.add("serial")
    return kinds


def _is_pure_context(line: str) -> bool:
    stripped = line.strip()
    if not stripped or _field_kinds(stripped):
        return not stripped
    return not _field_kinds(stripped)


def _block_kinds(lines: list[str]) -> set[str]:
    kinds = set()
    for line in lines:
        kinds |= _field_kinds(line)
    return kinds


def _block_has_entry(lines: list[str]) -> bool:
    for line in lines:
        for label, value in _line_fields(line):
            if label in _SERIAL_LABELS or label in _DIRECTION_LABELS:
                return True
            if label in _AMOUNT_LABELS and not value.startswith("均为"):
                return True
    return bool(_directions_in("\n".join(lines)) and any(_money_values(line) for line in lines))


def _serials_in(text: str) -> tuple[list[str], bool]:
    from apps.practice.ledger import normalize_serial, serial_is_incomplete

    found = []
    incomplete = False
    for line in (text or "").splitlines():
        for label, raw in _line_fields(line):
            if label not in _SERIAL_LABELS or not raw:
                continue
            if serial_is_incomplete(raw):
                incomplete = True
                continue
            serial = normalize_serial(raw)
            if serial and serial not in found:
                found.append(serial)
    return found, incomplete


def _directions_in(text: str) -> list[str]:
    found = []
    for line in (text or "").splitlines():
        for label, value in _line_fields(line):
            if label in _DIRECTION_LABELS:
                match = re.fullmatch(r"(收入|支出)[，,。；;]?", value)
            elif not label:
                match = re.match(r"^(收入|支出)(?=\s|[-+￥¥\d零〇一二三四五六七八九十百千两]|$)", value)
            else:
                continue
            if match and match[1] not in found:
                found.append(match[1])
    return found


def _iso_dates(text: str) -> list[str]:
    found = []
    for match in _DATE_TOKEN.finditer(_normalize_money_text(text)):
        raw = match.group(0)
        parts = re.findall(r"\d+", raw)
        if len(parts) != 3:
            continue
        try:
            iso = date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
        except ValueError:
            continue
        if iso not in found:
            found.append(iso)
    return found


_SUPPORTED_YUAN = {"美元", "美金", "港元", "欧元", "日元"}
_AMOUNT_YUAN = re.compile(r"(?:人民币)?[零〇一二三四五六七八九十百千万亿两]+")
_UNSUPPORTED_CURRENCY = re.compile(
    r"澳元|澳币|加元|加拿大元|加币|新元|新加坡元|韩元|新西兰元|瑞士法郎|\b(?:AUD|CAD|SGD|KRW|NZD|CHF)\b",
    re.I,
)
_YUAN_WORD = re.compile(r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{1,6})元")


def _has_unsupported_currency(text: str) -> bool:
    if _UNSUPPORTED_CURRENCY.search(text or ""):
        return True
    for match in _YUAN_WORD.finditer(text or ""):
        word = match.group(0)
        prefix = match.group(1)
        if word in _SUPPORTED_YUAN or _AMOUNT_YUAN.fullmatch(prefix):
            continue
        return True
    return False


def _declaration_lines(lines: list[str]) -> list[str]:
    found = []
    for line in lines:
        stripped = line.strip()
        if _currency_token(stripped):
            found.append(stripped)
            continue
        for label, value in _line_fields(stripped):
            if label in {"币种", "货币"}:
                found.append(f"{label}：{value}")
            elif label in _AMOUNT_LABELS and value.startswith("均为"):
                found.append(value[2:].strip())
    return found


def _currency_decision(lines: list[str], context: list[str], amount_index: int | None) -> tuple[str, str]:
    declared_lines = _declaration_lines([*context, *lines])
    amount_line = " ".join(_transaction_amount_sources(lines[amount_index])) if amount_index is not None else ""
    if _has_unsupported_currency("\n".join([*declared_lines, amount_line])):
        return "", "unsupported"
    for line in declared_lines:
        token = re.fullmatch(r"(?:币种|货币)\s*[:：]\s*(\S+)", line)
        if token and not _codes_in(line):
            return "", "unsupported"
    own = _codes_in(amount_line)
    declared = _codes_in("\n".join(declared_lines))
    if len(own) > 1 or len(declared) > 1:
        return "", "declared"
    if len(own) == 1 and len(declared) == 1 and own[0] != declared[0]:
        return "", "declared"
    if len(own) == 1:
        return own[0], ""
    if len(declared) == 1:
        return declared[0], ""
    if amount_index is not None:
        adjacent = _adjacent_currency(lines, amount_index)
        if adjacent:
            return adjacent, ""
    return "", ""


def _describe_block(lines: list[str], context: list[str]) -> dict:
    text = "\n".join(line.strip() for line in lines if line.strip())
    hits = []
    for index, line in enumerate(lines):
        values = _money_values(line)
        if not values:
            bare = _amount_on_line(lines, index)
            if bare is not None:
                values = [bare]
        if values:
            hits.append((index, values, line.strip()))
    directions = _directions_in(text)
    serials, serial_incomplete = _serials_in(text)
    dates = _iso_dates(text)
    amount = hits[0][1][0] if len(hits) == 1 and len(hits[0][1]) == 1 else None
    quote = hits[0][2] if hits else (lines[0].strip() if lines else "")
    currency, problem = _currency_decision(lines, context, hits[0][0] if len(hits) == 1 else None)
    conflict = problem == "declared"
    ambiguous = (
        len(hits) != 1
        or len(hits[0][1]) != 1
        or len(directions) != 1
        or len(serials) > 1
        or serial_incomplete
        or len(dates) > 1
        or bool(problem)
    )
    reason = ""
    if problem == "unsupported":
        reason = CURRENCY_UNSUPPORTED
        currency = ""
    elif serial_incomplete:
        reason = SERIAL_INCOMPLETE
        currency = ""
    elif conflict:
        reason = CURRENCY_DECLARED
        currency = ""
    elif ambiguous:
        reason = TRANSACTION_UNCLEAR
    direction = {"收入": "income", "支出": "expense"}.get(directions[0], "") if len(directions) == 1 else ""
    return {
        "text": text,
        "quote": text or quote,
        "amount": amount,
        "currency": "" if ambiguous else currency,
        "direction": "" if ambiguous else direction,
        "serial": serials[0] if len(serials) == 1 and not serial_incomplete else "",
        "occurred_on": dates[0] if len(dates) == 1 else "",
        "ambiguous": ambiguous,
        "currency_conflict": conflict,
        "reason": reason,
    }


def _is_currency_line(line: str) -> bool:
    if _field_kinds(line) & {"amount", "direction", "serial"}:
        return False
    return re.fullmatch(r"(币种|货币)\s*[:：]\s*\S+", line.strip()) is not None


def _is_date_line(line: str) -> bool:
    if _field_kinds(line) & {"amount", "direction", "serial"}:
        return False
    return bool(re.search(r"(记账日期|交易日期|交易日|日期)\s*[:：]", line)) and bool(_iso_dates(line))


def _mark_serial_clashes(rows: list[dict]) -> None:
    grouped = {}
    for row in rows:
        serial = row.get("serial") or ""
        if serial:
            grouped.setdefault(serial, []).append(row)
    for group in grouped.values():
        if len(group) < 2:
            continue
        directions = {row.get("direction") for row in group if row.get("direction")}
        currencies = {str(row.get("currency") or "").upper() for row in group if row.get("currency")}
        amounts = {row.get("amount") for row in group if row.get("amount") is not None}
        dates = {row.get("occurred_on") for row in group if row.get("occurred_on")}
        if len(directions) > 1:
            reason = SERIAL_DIRECTION
        elif len(currencies) > 1:
            reason = SERIAL_CURRENCY
        elif len(amounts) > 1:
            reason = "同一流水号的金额不一致，请先人工核对"
        elif len(dates) > 1:
            reason = SERIAL_DATE
        else:
            continue
        for row in group:
            row["ambiguous"] = True
            row["reason"] = reason


def transactions_on_page(text: str) -> list[dict]:
    context = []
    blocks = []
    current = []
    pending = []

    def flush():
        nonlocal current
        if current and _block_has_entry(current):
            blocks.append(current)
        elif current:
            context.extend(line for line in current if line.strip())
        current = []

    for line in (text or "").splitlines():
        if not line.strip():
            flush()
            continue
        if _is_date_line(line):
            if current and _block_has_entry(current) and _iso_dates("\n".join(current)):
                blocks.append(list(current))
                current = [line]
            elif current:
                current.append(line)
            else:
                pending.append(line)
            continue
        if _is_currency_line(line):
            if current and _block_has_entry(current) and any(_is_currency_line(item) for item in current):
                blocks.append(list(current))
                current = [line]
            elif current:
                current.append(line)
            else:
                pending.append(line)
            continue
        kinds = _field_kinds(line)
        if current and _block_has_entry(current) and kinds & _block_kinds(current):
            blocks.append(list(current))
            current = list(pending) + [line]
            pending = []
            continue
        if not current and pending:
            current = list(pending)
            pending = []
        if not current and _is_pure_context(line):
            context.append(line)
            continue
        current.append(line)
    flush()
    rows = [_describe_block(block, context) for block in blocks]
    if len(rows) == 1 and not rows[0]["occurred_on"]:
        page_dates = _iso_dates(text)
        if len(page_dates) == 1:
            rows[0]["occurred_on"] = page_dates[0]
    _mark_serial_clashes(rows)
    return rows


def _token_continues(char: str) -> bool:
    return char.isascii() and (char.isalnum() or char in "_/-")


def _contains_at_boundary(haystack: str, needle: str) -> bool:
    if not needle:
        return False
    start = 0
    while True:
        index = haystack.find(needle, start)
        if index < 0:
            return False
        end = index + len(needle)
        before = index == 0 or not _token_continues(haystack[index - 1])
        after = end == len(haystack) or not _token_continues(haystack[end])
        if before and after:
            return True
        start = index + 1


def _quote_identifies(row: dict, needle: str) -> bool:
    quote = (row.get("quote") or "").strip()
    needle = (needle or "").strip()
    if not quote or not needle:
        return False
    if needle == quote or _contains_at_boundary(needle, quote):
        return True
    if not _contains_at_boundary(quote, needle):
        return False
    quoted = _explicit_amount(needle)
    amount = row.get("amount")
    return quoted is not None and amount is not None and quoted.copy_abs() == amount.copy_abs()


def _transaction_for_quote(page_text: str, quote: str):
    needle = (quote or "").strip()
    rows = transactions_on_page(page_text)
    if not needle or not rows:
        return None
    hits = [row for row in rows if _quote_identifies(row, needle)]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        return {
            "text": needle,
            "quote": needle,
            "amount": None,
            "currency": "",
            "direction": "",
            "serial": "",
            "occurred_on": "",
            "ambiguous": True,
            "currency_conflict": False,
            "reason": TRANSACTION_UNCLEAR,
        }
    return None


def _non_transaction_amount(page_text: str, quote: str) -> Decimal | None:
    """For statements such as a client's claim, require support on the original line."""
    needle = (quote or "").strip()
    if not needle:
        return None
    quoted = _explicit_amount(needle)
    lines = (page_text or "").splitlines() or [page_text or ""]
    for index, line in enumerate(lines):
        if needle in line:
            found = _amount_on_line(lines, index)
            if found is not None and (needle == line.strip() or quoted == found):
                return found
    return None


def _line_with_money(text: str, needle: str) -> tuple[str, Decimal | None, str]:
    lines = (text or "").splitlines() or [text or ""]
    for index, line in enumerate(lines):
        if needle not in line:
            continue
        amount = _explicit_amount(line)
        if amount is None:
            continue
        return line.strip(), amount, _currency_around(lines, index)
    return "", None, ""


def _amount_near(text: str, needle: str) -> Decimal | None:
    _quote, amount, _currency = _line_with_money(text, needle)
    return amount


def _review_if_money_is_incomplete(item: dict) -> dict:
    amount = item.get("amount")
    direction = item.get("direction") or ""
    currency = _currency_token(item.get("currency"))
    if item.get("status") == SkillSuggestion.REFUSED:
        return item
    if amount is None and direction not in {"income", "expense"}:
        return item
    if amount is None:
        return _mark_review(item, AMOUNT_BASIS)
    if not currency:
        return _mark_review(item, CURRENCY_UNCLEAR)
    return item


def _mark_review(item: dict, reason: str) -> dict:
    reviewed = dict(item)
    reviewed["status"] = SkillSuggestion.REFUSED
    reviewed["refusal"] = reason
    reviewed["unknown"] = _join_unknown(str(item.get("unknown") or ""), reason)
    reviewed["next_step"] = "请改用人工核对"
    reviewed["currency"] = _currency_token(item.get("currency"))
    return reviewed


def _fact_from_model(page, candidate, quote, unknown, next_step, item, **fields) -> dict:
    page_text = page.text if page is not None else ""
    model_amount = _decimal_or_none(item.get("amount"))
    model_currency = _currency_token(item.get("currency"))
    model_direction = str(item.get("direction") or "")
    quoted_amount = _explicit_amount(quote)
    txn = _transaction_for_quote(page_text, quote)
    reason = ""
    if txn is not None:
        blocked = txn.get("ambiguous") or txn.get("currency_conflict")
        source_amount = None if blocked else txn.get("amount")
        source_currency = "" if blocked else (txn.get("currency") or "")
        source_direction = "" if blocked else (txn.get("direction") or "")
        if txn.get("currency_conflict"):
            reason = CURRENCY_DECLARED
        elif txn.get("ambiguous"):
            reason = txn.get("reason") or TRANSACTION_UNCLEAR
        elif quoted_amount is not None and source_amount is not None and quoted_amount != source_amount:
            reason = AMOUNT_CONFLICT
        elif model_amount is not None and source_amount is not None and model_amount != source_amount:
            reason = AMOUNT_CONFLICT
        elif model_amount is not None and source_amount is None:
            reason = AMOUNT_BASIS
        elif model_currency and source_currency and model_currency != source_currency:
            reason = CURRENCY_CONFLICT
        elif model_direction in {"income", "expense"} and source_direction != model_direction:
            reason = DIRECTION_CONFLICT
        elif source_amount is not None and not source_currency:
            reason = CURRENCY_UNCLEAR
        amount = txn.get("amount") if txn.get("amount") is not None else source_amount
        direction = source_direction if not reason else ""
        currency = source_currency
    else:
        source_amount = _non_transaction_amount(page_text, quote)
        # 仅限按本案原页重新解析过的完整付款句。流水仍走上面的独立核验。
        payment = None
        if hasattr(page, "relation_context") and candidate.strip().rstrip("。；;") == quote.strip().rstrip("。；;"):
            payment = next((e for e in page.relation_context[1]
                            if e["quote"].rstrip("。；;") == quote.strip().rstrip("。；;")), None)
        if payment and source_amount is None:
            source_amount = Decimal(payment["amount"])
        source_currency = _currency_for_quote(page_text, quote) if source_amount is not None else ""
        if payment and source_amount != Decimal(payment["amount"]):
            reason = AMOUNT_CONFLICT
        elif payment and source_currency and source_currency != payment["currency"]:
            reason = CURRENCY_CONFLICT
        elif model_currency and source_currency and model_currency != source_currency:
            reason = CURRENCY_CONFLICT
        elif model_amount is not None and source_amount is None:
            reason = AMOUNT_BASIS
        elif source_amount is not None and model_amount is not None and source_amount != model_amount:
            reason = AMOUNT_CONFLICT
        elif model_direction in {"income", "expense"} and source_amount is None:
            reason = AMOUNT_BASIS
        elif model_direction in {"income", "expense"}:
            reason = DIRECTION_CONFLICT
        elif source_amount is not None and not source_currency:
            reason = CURRENCY_UNCLEAR
        amount = source_amount if source_amount is not None else None
        direction = model_direction if not reason else ""
        currency = source_currency
    built = _item(
        page,
        candidate,
        quote,
        unknown,
        next_step,
        amount=amount,
        currency=currency,
        direction=direction,
        **fields,
    )
    if txn is not None and txn.get("occurred_on"):
        built["occurred_on"] = txn["occurred_on"]
    if reason:
        return _mark_review(built, reason)
    return built


def _page_text_for_suggestion(suggestion) -> str:
    if not suggestion.material_id or not suggestion.page_number:
        return ""
    page = MaterialPage.objects.filter(material_id=suggestion.material_id, page_number=suggestion.page_number).first()
    return page.text if page is not None and page.status == MaterialPage.EXTRACTED else ""


def _block_accept(suggestion) -> str | None:
    if suggestion.amount is not None and suggestion.amount <= 0:
        return "金额必须大于零"
    text = _page_text_for_suggestion(suggestion)
    quote = suggestion.support_quote or ""
    stored_currency = _currency_token(suggestion.currency)
    if text:
        if suggestion.kind in {"fact", "event"}:
            review = evidence_review.inspect(suggestion.candidate, quote, text)
            if review.hold:
                return review.message
        txn = _transaction_for_quote(text, quote)
        if txn is not None and txn.get("currency_conflict"):
            return CURRENCY_DECLARED
        if txn is not None and txn.get("ambiguous"):
            return txn.get("reason") or TRANSACTION_UNCLEAR
        source_amount = txn["amount"] if txn is not None else _non_transaction_amount(text, quote)
        source_currency = txn["currency"] if txn is not None else _currency_for_quote(text, quote)
        if source_currency and stored_currency and source_currency != stored_currency:
            return CURRENCY_CONFLICT
        if suggestion.amount is not None and source_amount is None:
            return AMOUNT_BASIS
        if suggestion.amount is not None and source_amount is not None and suggestion.amount != source_amount:
            return AMOUNT_CONFLICT
        if suggestion.direction in {"income", "expense"} and (txn is None or txn["direction"] != suggestion.direction):
            return DIRECTION_CONFLICT
        if suggestion.amount is not None and (not stored_currency or not source_currency):
            return CURRENCY_UNCLEAR
        return None
    if suggestion.amount is not None or suggestion.direction in {"income", "expense"}:
        return AMOUNT_BASIS
    return None


def _negative(text: str) -> bool:
    return bool(_NEGATION.search(text or ""))


def _core(text: str) -> str:
    return re.sub(r"[\W_]+", "", _NEGATION.sub("", text or ""), flags=re.UNICODE)


def _longest_piece(first: str, second: str) -> str:
    if len(first) > len(second):
        first, second = second, first
    for size in range(len(first), 1, -1):
        for index in range(len(first) - size + 1):
            piece = first[index : index + size]
            if piece in second:
                return piece
    return ""


def _common(left: str, right: str) -> str:
    return _longest_piece(_core(left), _core(right))


def _shared_length(left: str, right: str) -> int:
    first, second = _core(left), _core(right)
    total = 0
    while True:
        piece = _longest_piece(first, second)
        if len(piece) < 2:
            return total
        total += len(piece)
        first = first.replace(piece, "", 1)
        second = second.replace(piece, "", 1)


def _poles_conflict(left: str, right: str) -> bool:
    for positive, negative in ((_OPEN_DEBT, _SETTLED_DEBT), (_PASS_QUALITY, _FAIL_QUALITY)):
        left_pos = any(flag in left for flag in positive)
        left_neg = states_settled_debt(left) if negative is _SETTLED_DEBT else any(flag in left for flag in negative)
        right_pos = any(flag in right for flag in positive)
        right_neg = states_settled_debt(right) if negative is _SETTLED_DEBT else any(flag in right for flag in negative)
        if (left_pos and not left_neg and right_neg and not right_pos) or (
            right_pos and not right_neg and left_neg and not left_pos
        ):
            return True
    return False


def _focus_line(text: str, subject: str) -> str:
    best = ""
    best_score = 0
    for line in (text or "").splitlines() or [text or ""]:
        cleaned = line.strip()
        shared = _shared_length(subject, cleaned)
        if shared > best_score or (shared == best_score and shared and len(cleaned) > len(best)):
            best = cleaned
            best_score = shared
    return best or (text or "")


def _quote_for_claim(text: str, claim: str) -> str:
    return _focus_line(text, claim) if _common(claim, text) else ""


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_WAN = re.compile(r"([零〇一二三四五六七八九十百千两\d]+(?:\.\d+)?)\s*万")


def _cn_int(text: str) -> int:
    total = 0
    current = 0
    for char in text:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            total += (current or 1) * _CN_UNITS[char]
            current = 0
    return total + current


def mentioned_amounts(text: str) -> list[Decimal]:
    found = []
    for match in _WAN.finditer(text or ""):
        raw = match.group(1)
        if re.fullmatch(r"\d+(?:\.\d+)?", raw):
            found.append((Decimal(raw) * Decimal("10000")).quantize(Decimal("0.01")))
        elif raw and all(char in _CN_DIGITS or char in _CN_UNITS for char in raw):
            found.append((Decimal(_cn_int(raw)) * Decimal("10000")).quantize(Decimal("0.01")))
    for line in (text or "").splitlines() or [text or ""]:
        if "金额" in line or "元" in line:
            amount = _parse_money(line)
            if amount is not None and amount not in found:
                found.append(amount)
    unique = []
    for amount in found:
        if amount not in unique:
            unique.append(amount)
    return unique


def _join_unknown(current: str, extra: str) -> str:
    if extra in (current or ""):
        return current
    if not current:
        return extra
    return f"{current}。{extra}"


def _decimal_or_none(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except Exception:
        return None


def _first_date(text: str) -> str:
    match = DATE_RE.search(text)
    return match.group(0) if match else ""


def _stored_date(value):
    if isinstance(value, date):
        return value
    if isinstance(value, str) and DATE_RE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _page_number_of(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit() and int(value) > 0:
        return int(value)
    return None


def _page_for_quote(pages: list[MaterialPage], quote: str, raw_page):
    number = _page_number_of(raw_page)
    matches = [page for page in pages if quote_on_page(page.text or "", quote)]
    if number is not None:
        numbered = [page for page in matches if page.page_number == number]
        return numbered[0] if numbered else None
    return matches[0] if matches else None


def _cited_page(pages: list[MaterialPage], raw_page):
    number = _page_number_of(raw_page)
    if number is None:
        return pages[0] if pages else None
    for page in pages:
        if page.page_number == number:
            return page
    return pages[0] if pages else None


def _ephemeral_payload(item: dict) -> dict:
    page = item.get("page")
    material = page.material if isinstance(page, MaterialPage) else None
    occurred = _stored_date(item.get("occurred_on"))
    return {
        "id": None,
        "kind": item.get("kind") or "fact",
        "candidate": item.get("candidate") or "",
        "material_id": material.id if material is not None else None,
        "material_version": material.version_number if material is not None else None,
        "page_number": page.page_number if isinstance(page, MaterialPage) else None,
        "occurred_on": occurred.isoformat() if occurred else None,
        "support_quote": item.get("support_quote") or "",
        "unknown": item.get("unknown") or "",
        "next_step": item.get("next_step") or "",
        "amount": format(item["amount"], "f") if item.get("amount") is not None else None,
        "currency": _currency_token(item.get("currency")),
        "direction": item.get("direction") or "",
        "support_scope": item.get("support_scope") or "",
        "relation": item.get("relation") or "",
        "supports": item.get("supports"),
        "status": item.get("status") or SkillSuggestion.PROPOSED,
        "refusal": item.get("refusal") or "",
        "record_version": None,
        "stored": False,
    }


def _best_sentence(text: str, claim: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned and cleaned in claim:
            return cleaned
    return ""


def _join_unknown(current: str, extra: str) -> str:
    if extra in current:
        return current
    if not current:
        return extra
    return f"{current}。{extra}"
