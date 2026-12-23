"""Original-file lookup stays separate from de-identified case cards."""

import re
from datetime import date

from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.accounts.models import Team, TeamMembership
from apps.accounts.roles import ASSISTANT, REVIEWER
from apps.practice.access import HIDDEN, can_view_matter, has_role, is_lawyer, matter_for_member
from apps.practice.fulfillment import archive_locked, lock_for_write
from apps.practice.models import (
    ArchiveRecord,
    CaseCard,
    CaseCardAdoption,
    Issue,
    MaterialPage,
    MaterialRecord,
    MatterStanding,
    PotentialMatter,
    WorkTask,
)

NO_MATCH = "在当前获准范围内未找到可比案例"
PURPOSE = "类案对照"
INSPECTION_TERMS = ("检验", "批次", "检测报告", "样品编号")
UNKNOWN = {"", "unknown", "未知", "待核", "未核实"}
DEFAULT_QUESTIONS = [
    "能否提供完整报告及附件？",
    "报告中的样品编号如何对应到送货单？",
    "买方哪天、通过什么方式首次提出异议？",
]
CANNOT_COPY = "旧案能提供核对材料的方法，不能说明扣款有法律依据，也不能据此建议本案接受相同比例的折让。"
EDITABLE_FIELDS = (
    "title",
    "background",
    "facts_and_evidence",
    "approaches_and_result",
    "lawyer_review",
    "cannot_copy",
    "jurisdiction",
    "rule_version",
    "stance",
    "procedure_stage",
)


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _can_work(user) -> bool:
    return is_lawyer(user) or has_role(user, ASSISTANT)


def _user_team_ids(user) -> set[int]:
    return set(TeamMembership.objects.filter(user=user).values_list("team_id", flat=True))


def _inspection(text: str) -> bool:
    return any(term in text for term in INSPECTION_TERMS)


def _affirmative_lines(text: str):
    # Requests, denials and unresolved statements cannot establish signing or linkage.
    for line in re.split(r"[。；;\n]", text):
        if not re.search(r"未|不明|没有|无法|待核|缺|无双方|无签|并非|不是|待签|否认|尚无|待补|索取|请提供|需提供|能否|是否|[?？]", line):
            yield line


def _has_signature(text: str) -> bool:
    return any(re.search(r"签署版|双方(?:已)?签[字署]", line) for line in _affirmative_lines(text))


def _evidence_profile(matter: PotentialMatter) -> dict:
    # Inspect current, readable pages separately. A missing signal is not evidence of a screenshot.
    held = MaterialRecord.objects.filter(matter=matter, state=MaterialRecord.HELD)
    superseded = held.filter(previous_id__isnull=False).values("previous_id")
    pages = MaterialPage.objects.filter(
        material__in=held.exclude(pk__in=superseded), status=MaterialPage.EXTRACTED,
    ).order_by("-material_id", "page_number")
    profile = dict(inspection=False, signed=False, screenshot=False, batch=False, linked=False)
    for text in pages.values_list("text", flat=True):
        if not _inspection(text):
            continue
        profile["inspection"] = True
        profile["screenshot"] |= bool(re.search(r"截图|草稿|未签署|签署页[:：]未见", text))
        profile["signed"] |= _has_signature(text)
        for line in _affirmative_lines(text):
            if re.search(r"批次(?:号)?[：:\s]*[A-Za-z0-9第零一二三四五六七八九十]", line):
                profile["batch"] = True
            if "样品编号" in line and re.search(r"对应.{0,6}(?:运单|送货单|批次)", line):
                profile["linked"] = True
    return profile


def _identity_tokens(matter: PotentialMatter) -> list[str]:
    tokens = [matter.client_party, matter.counterparty]
    tokens.extend(re.split(r"[、,，;；\n]", matter.related_parties or ""))
    names = MaterialRecord.objects.filter(matter=matter).values_list("original_name", flat=True)
    tokens.extend(names)
    return [token.strip() for token in tokens if token and token.strip()]


def _leaks_identity(card: CaseCard) -> bool:
    # Review the same text that will appear in the published card.
    public = _public_card(card)
    fields = [public["issue_title"], *(public[key] for key in EDITABLE_FIELDS), *public["suggested_questions"]]
    blob = "\n".join(fields).casefold()
    return any(token.casefold() in blob for token in _identity_tokens(card.matter))


def _public_card(card: CaseCard) -> dict:
    return {
        "id": card.id,
        "title": card.title,
        "issue_title": card.issue_title,
        "version": card.version,
        "status": card.status,
        "purpose": card.purpose,
        "valid_until": None if card.valid_until is None else card.valid_until.isoformat(),
        "jurisdiction": card.jurisdiction,
        "rule_version": card.rule_version,
        "stance": card.stance,
        "procedure_stage": card.procedure_stage,
        "background": card.background,
        "facts_and_evidence": card.facts_and_evidence,
        "approaches_and_result": card.approaches_and_result,
        "lawyer_review": card.lawyer_review,
        "cannot_copy": card.cannot_copy,
        "suggested_questions": list(card.suggested_questions or []),
        "visible_team_id": card.visible_team_id,
        "record_version": card.record_version,
    }


def _source_card(card: CaseCard) -> dict:
    payload = _public_card(card)
    payload["matter_id"] = card.matter_id
    payload["reuse_allowed"] = card.reuse_allowed
    payload["identity_checked"] = card.identity_checked
    payload["deidentified"] = card.deidentified
    return payload


def _reviewer_card(card: CaseCard) -> dict:
    payload = _source_card(card)
    payload["teams"] = [
        {"id": team.id, "name": team.name}
        for team in Team.objects.filter(firm_id=card.firm_id).order_by("id")
    ]
    return payload


def _card_live(card: CaseCard, today=None) -> bool:
    today = today or timezone.localdate()
    if card.status != CaseCard.PUBLISHED or not (card.reuse_allowed and card.identity_checked and card.deidentified):
        return False
    if card.valid_until is None or card.valid_until < today:
        return False
    return True


def _can_read_published(user, card: CaseCard) -> bool:
    if user is None or card.firm_id != getattr(user, "firm_id", None):
        return False
    if not _card_live(card):
        return False
    if card.visible_team_id is None:
        return False
    if card.purpose != PURPOSE:
        return False
    return card.visible_team_id in _user_team_ids(user)


def list_archives(user, query=None) -> dict:
    query = query or {}
    year = _text(query.get("year") if hasattr(query, "get") else "")
    matter_type = _text(query.get("matter_type") if hasattr(query, "get") else "")
    rows = []
    archives = ArchiveRecord.objects.filter(locked=True).select_related("matter", "matter__team").order_by("-id")
    seen = set()
    for archive in archives:
        if archive.matter_id in seen:
            continue
        if not can_view_matter(user, archive.matter):
            continue
        closed_on = archive.approved_at or archive.created_at
        archive_year = str(timezone.localtime(closed_on).year) if closed_on is not None else ""
        if year and archive_year != year:
            continue
        if matter_type and matter_type not in (archive.matter.matter_type or ""):
            continue
        seen.add(archive.matter_id)
        rows.append(
            {
                "matter_id": archive.matter_id,
                "archive_id": archive.id,
                "client_party": archive.matter.client_party,
                "matter_type": archive.matter.matter_type,
                "team": archive.matter.team.name,
                "year": archive_year,
                "locked": True,
            }
        )
    return {"results": rows}


def _draft_from_matter(matter: PotentialMatter, issue_title: str) -> dict:
    standing = MatterStanding.objects.filter(matter=matter).first()
    inspection = _inspection(issue_title)
    profile = _evidence_profile(matter) if inspection else {}
    facts = []
    if profile.get("signed"):
        facts.append("卷内有签署版检验记录。")
    elif profile.get("inspection"):
        facts.append("卷内检验记录的签署情况仍待核。")
    if profile.get("linked"):
        facts.append("样品编号与送货或批次的对应关系已写明。")
    elif inspection:
        facts.append("样品编号与送货批次的对应关系仍待核。")
    if not facts:
        facts.append("卷内已入卷材料可按争点核对，未知项保持未知。")
    result = "结果未知"
    if standing is not None and standing.outcome == MatterStanding.OUTCOME_SETTLED:
        result = "双方和解。和解经过与实际履行分开记录，和解比例不作为裁判尺度。"
    elif standing is not None and standing.performance_status == MatterStanding.PERFORMANCE_PAID:
        result = "履行已按凭证核销。程序结果仍按卷内已知记录。"
    title = "质量扣款争议中，如何核实检验报告对应的批次"
    if not inspection:
        title = issue_title
    procedure = ""
    if standing is not None:
        procedure = standing.procedure_status
    return {
        "title": title[:200],
        "background": f"业务类型：{matter.matter_type}。代理立场、法域和规则版本由律师补核。",
        "facts_and_evidence": "".join(facts),
        "approaches_and_result": result,
        "lawyer_review": "",
        "cannot_copy": CANNOT_COPY if inspection else "需核对本案事实和适用规则，不能沿用旧案结论。",
        "suggested_questions": list(DEFAULT_QUESTIONS) if inspection else ["本案争点还有哪些事实和证据需要核实？"],
        "procedure_stage": procedure[:80],
    }


def _valid_questions(questions) -> bool:
    return isinstance(questions, list) and bool(questions) and all(0 < len(_text(q)) <= 200 for q in questions)


def _apply_card_fields(card: CaseCard, payload: dict) -> None:
    if not isinstance(payload, dict):
        return
    limits = {
        "title": 200,
        "jurisdiction": 80,
        "rule_version": 80,
        "stance": 80,
        "procedure_stage": 80,
    }
    for field in EDITABLE_FIELDS:
        if field not in payload:
            continue
        value = _text(payload.get(field))
        if not value:
            continue
        setattr(card, field, value[: limits.get(field, 4000)])
    if isinstance(payload.get("suggested_questions"), list):
        card.suggested_questions = [str(item).strip() for item in payload.get("suggested_questions") if str(item).strip()]


@transaction.atomic
def create_card_draft(user, matter_id: int, payload: dict):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "立案后才能整理案例卡", None
    if not archive_locked(matter):
        return 403, "归档锁定后才能生成案例卡草稿", None
    if not _can_work(user):
        return 403, "当前身份不能整理案例卡", None
    issue_title = _text(payload.get("issue_title") if isinstance(payload, dict) else "")
    if not issue_title:
        issue = Issue.objects.filter(matter=matter).order_by("id").first()
        if issue is None:
            return 400, "请先选择或填写本案争点", None
        issue_title = issue.title
    questions = payload.get("suggested_questions")
    if questions is not None and not _valid_questions(questions):
        return 400, "追问须为非空文本，每条最多 200 字", None
    draft = _draft_from_matter(matter, issue_title)
    card = CaseCard.objects.create(
        firm_id=matter.firm_id,
        matter=matter,
        issue_title=issue_title[:200],
        title=_text(payload.get("title"))[:200] or draft["title"],
        background=_text(payload.get("background")) or draft["background"],
        facts_and_evidence=_text(payload.get("facts_and_evidence")) or draft["facts_and_evidence"],
        approaches_and_result=_text(payload.get("approaches_and_result")) or draft["approaches_and_result"],
        lawyer_review=_text(payload.get("lawyer_review")),
        cannot_copy=_text(payload.get("cannot_copy")) or draft["cannot_copy"],
        suggested_questions=[q.strip() for q in questions] if questions else draft["suggested_questions"],
        jurisdiction=_text(payload.get("jurisdiction"))[:80],
        rule_version=_text(payload.get("rule_version"))[:80],
        stance=_text(payload.get("stance"))[:80],
        procedure_stage=_text(payload.get("procedure_stage"))[:80] or draft["procedure_stage"],
        created_by=user,
    )
    record_audit(user, "card.draft", "生成案例卡草稿", target_type="card", target_id=card.id)
    return 201, "", _source_card(card)


def list_matter_cards(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        if has_role(user, REVIEWER):
            matter = PotentialMatter.objects.filter(pk=matter_id, firm_id=user.firm_id).first()
        if matter is None:
            return 404, HIDDEN, None
        cards = CaseCard.objects.filter(matter=matter, status__in=[CaseCard.PENDING, CaseCard.PUBLISHED, CaseCard.NEEDS_REVIEW])
        return 200, "", {"results": [_reviewer_card(card) for card in cards]}
    return 200, "", {"results": [_source_card(card) for card in CaseCard.objects.filter(matter=matter)]}


def _card_for_source(user, card_id: int, *, lock=False):
    rows = CaseCard.objects.select_related("matter")
    if lock:
        rows = rows.select_for_update(of=("self",))
    card = rows.filter(pk=card_id).first()
    if card is None:
        return None
    if matter_for_member(user, card.matter_id) is not None:
        return card
    if has_role(user, REVIEWER) and card.firm_id == user.firm_id:
        return card
    return None


@transaction.atomic
def submit_card(user, card_id: int, payload: dict):
    card = _card_for_source(user, card_id, lock=True)
    if card is None or matter_for_member(user, card.matter_id) is None:
        return 404, HIDDEN, None
    if not _can_work(user):
        return 403, "当前身份不能提交案例卡", None
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != card.record_version:
        return 409, "记录已更新，请重新核对", None
    if card.status not in {CaseCard.DRAFT, CaseCard.NEEDS_REVIEW}:
        return 409, "这张案例卡当前不能提交审核", None
    if not _valid_questions(payload.get("suggested_questions", card.suggested_questions)):
        return 400, "追问须为非空文本，每条最多 200 字", None
    _apply_card_fields(card, payload)
    if _leaks_identity(card):
        return 400, "草稿仍含身份线索，不能提交发布", None
    card.status = CaseCard.PENDING
    card.record_version += 1
    card.save()
    record_audit(user, "card.submit", "提交案例卡审核", target_type="card", target_id=card.id)
    return 200, "", _source_card(card)


@transaction.atomic
def review_card(user, card_id: int, payload: dict):
    card = CaseCard.objects.select_for_update(of=("self",)).select_related("matter").filter(pk=card_id).first()
    if card is None or card.firm_id != user.firm_id:
        return 404, HIDDEN, None
    if not has_role(user, REVIEWER):
        return 403, "案例卡由指定审核人发布", None
    if card.created_by_id == user.id:
        return 403, "不能批准自己提交的操作", None
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    expected = payload.get("record_version")
    if not isinstance(expected, int) or expected != card.record_version:
        return 409, "记录已更新，请重新核对", None
    if card.status != CaseCard.PENDING:
        return 409, "这张案例卡尚未提交审核", None
    if payload.get("reuse_allowed") is not True or payload.get("identity_checked") is not True or payload.get("deidentified") is not True:
        return 400, "发布前须确认复用许可、身份线索和脱敏结果", None
    team_id = payload.get("visible_team_id")
    if isinstance(team_id, str) and team_id.isdigit():
        team_id = int(team_id)
    team = Team.objects.filter(pk=team_id, firm_id=card.firm_id).first()
    purpose = _text(payload.get("purpose"))
    valid_until = None
    raw_until = _text(payload.get("valid_until"))
    if raw_until:
        try:
            valid_until = date.fromisoformat(raw_until)
        except ValueError:
            return 400, "日期格式不正确", None
    if team is None or purpose != PURPOSE or valid_until is None:
        return 400, "请限定可见团队、用途和有效期", None
    if not _valid_questions(card.suggested_questions):
        return 400, "请先重新核对追问内容", None
    if _leaks_identity(card):
        return 400, "草稿仍含身份线索，不能发布", None
    card.reuse_allowed = True
    card.identity_checked = True
    card.deidentified = True
    card.visible_team = team
    card.purpose = purpose[:50]
    card.valid_until = valid_until
    card.status = CaseCard.PUBLISHED
    card.reviewed_by = user
    card.published_at = timezone.now()
    card.record_version += 1
    card.version += 1
    card.save()
    record_audit(user, "card.publish", "发布案例卡", target_type="card", target_id=card.id)
    return 200, "", _reviewer_card(card)


def _notify_adopters(card: CaseCard) -> None:
    matter_ids = set(CaseCardAdoption.objects.filter(
        card=card, card_version=card.version,
    ).exclude(matter__standing__closed=True).values_list("matter_id", flat=True))
    for matter_id in matter_ids:
        exists = WorkTask.objects.filter(
            matter_id=matter_id,
            kind=WorkTask.CARD_REVIEW,
            status=WorkTask.OPEN,
            title="类案对照需复核",
        ).exists()
        if not exists:
            WorkTask.objects.create(matter_id=matter_id, title="类案对照需复核", kind=WorkTask.CARD_REVIEW)


@transaction.atomic
def withdraw_card(user, card_id: int, payload: dict):
    card = CaseCard.objects.select_for_update(of=("self",)).select_related("matter").filter(pk=card_id).first()
    if card is None or card.firm_id != user.firm_id:
        return 404, HIDDEN, None
    if not (has_role(user, REVIEWER) or matter_for_member(user, card.matter_id) is not None):
        return 404, HIDDEN, None
    if not (is_lawyer(user) or has_role(user, REVIEWER)):
        return 403, "当前身份不能撤回案例卡", None
    expected = payload.get("record_version") if isinstance(payload, dict) else None
    if not isinstance(expected, int) or expected != card.record_version:
        return 409, "记录已更新，请重新核对", None
    card.status = CaseCard.WITHDRAWN
    card.withdrawn_at = timezone.now()
    card.record_version += 1
    card.save(update_fields=["status", "withdrawn_at", "record_version"])
    _notify_adopters(card)
    record_audit(user, "card.withdraw", "撤回案例卡", target_type="card", target_id=card.id)
    if matter_for_member(user, card.matter_id) is not None or has_role(user, REVIEWER):
        return 200, "", _source_card(card)
    return 200, "", {"id": card.id, "status": card.status}


@transaction.atomic
def mark_matter_cards_changed(matter: PotentialMatter) -> None:
    cards = CaseCard.objects.select_for_update().filter(
        matter=matter, status__in=[CaseCard.PUBLISHED, CaseCard.PENDING, CaseCard.DRAFT, CaseCard.NEEDS_REVIEW],
    ).order_by("pk")
    for card in cards:
        if card.status == CaseCard.PUBLISHED:
            _notify_adopters(card)
        card.status = CaseCard.NEEDS_REVIEW
        card.reuse_allowed = card.identity_checked = card.deidentified = False
        card.record_version += 1
        card.save(update_fields=["status", "record_version", "reuse_allowed", "identity_checked", "deidentified"])


@transaction.atomic
def flag_matter_cards(user, matter_id: int, payload: dict):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if not is_lawyer(user) or matter.assignee_id != user.id:
        return 403, "旧案变化由承办律师登记", None
    reason = _text(payload.get("reason") if isinstance(payload, dict) else "")
    if reason not in {"judgment_changed", "authorization_withdrawn", "performance_changed"}:
        return 400, "请说明旧案变化原因", None
    mark_matter_cards_changed(matter)
    record_audit(user, "card.recheck", "旧案变化后暂停案例卡推荐", target_type="matter", target_id=matter.id)
    return 200, "", {"detail": "相关案例卡已停止推荐"}


def get_card(user, card_id: int):
    card = CaseCard.objects.select_related("matter").filter(pk=card_id).first()
    if card is None:
        return 404, HIDDEN, None
    if matter_for_member(user, card.matter_id) is not None:
        return 200, "", _source_card(card)
    if has_role(user, REVIEWER) and card.firm_id == user.firm_id:
        return 200, "", _reviewer_card(card)
    if not _can_read_published(user, card):
        return 404, HIDDEN, None
    return 200, "", _public_card(card)


def _unknown_or_diff(label: str, left: str, right: str, similarities: list[str], differences: list[str]) -> None:
    if left.casefold() in UNKNOWN or right.casefold() in UNKNOWN:
        differences.append(f"{label}尚未同时核实，未知项不算相同。")
        return
    if left == right:
        similarities.append(f"两案{label}相同。")
        return
    differences.append(f"两案{label}不同。")


def _same_issue(left: str, right: str) -> bool:
    def normalized(text):
        return re.sub(r"[\s？?，。、]|是否", "", text).casefold()

    return bool(left and right and normalized(left) and normalized(left) == normalized(right))


def _counterexamples(card: CaseCard, visible: list[CaseCard]) -> list[str]:
    rows = []
    for other in visible:
        if other.pk == card.pk:
            continue
        if not _same_issue(other.issue_title, card.issue_title):
            continue
        if (other.approaches_and_result or "") != (card.approaches_and_result or ""):
            rows.append(f"另有获准卡片“{other.title}”记录了不同结果，不能只按相同案由沿用。")
    if not rows:
        rows.append("当前获准范围内未找到结果相反的对照卡。")
    return rows


def _compare(card, matter, payload, profile, visible, procedure):
    similarities = []
    differences = []
    if matter.matter_type and matter.matter_type in (card.background or ""):
        similarities.append("两案业务类型相同。")
    issue = _text(payload.get("issue_title"))
    if _same_issue(issue, card.issue_title):
        similarities.append("对照争点相同。")
    _unknown_or_diff("代理立场", _text(payload.get("stance")), card.stance, similarities, differences)
    _unknown_or_diff("法域", _text(payload.get("jurisdiction")), card.jurisdiction, similarities, differences)
    _unknown_or_diff("规则版本", _text(payload.get("rule_version")), card.rule_version, similarities, differences)
    _unknown_or_diff("程序阶段", procedure, card.procedure_stage, similarities, differences)
    if profile["inspection"] and _inspection(card.issue_title):
        similarities.append("两案都涉及检验记录或批次核对。")
        if not profile["signed"]:
            if profile["screenshot"]:
                differences.append("本案见报告截图或草稿，尚未核实完整签署页。")
            else:
                differences.append("本案检验记录的签署情况待核。")
            if _has_signature(card.facts_and_evidence):
                differences.append("旧案有签署版记录，本案仍须核实。")
        if not profile["batch"]:
            differences.append("本案批次号尚未核实。")
        elif not profile["linked"]:
            differences.append("本案样品编号与送货单的对应关系仍待核。")
    if not differences:
        differences.append("仍须逐项核实本案证据。")
    result = _public_card(card)
    result["similarities"] = similarities or ["已知相同点不足，未知项不算相同。"]
    result["differences"] = differences
    result["counterexamples"] = _counterexamples(card, visible)
    result["cannot_copy"] = card.cannot_copy or CANNOT_COPY
    result["suggested_questions"] = list(card.suggested_questions or DEFAULT_QUESTIONS)
    result["comparison_basis"] = {
        "issue_title": issue,
        "stance": _text(payload.get("stance")),
        "jurisdiction": _text(payload.get("jurisdiction")),
        "rule_version": _text(payload.get("rule_version")),
        "procedure_stage": procedure,
        "evidence": "签署版" if profile["signed"] else ("截图或草稿" if profile["screenshot"] else "待核"),
    }
    return result


def _matches_filters(card: CaseCard, payload: dict) -> bool:
    issue = _text(payload.get("issue_title"))
    if issue and not _same_issue(issue, card.issue_title) and issue not in card.issue_title and issue not in card.title:
        return False
    for field in ("stance", "jurisdiction", "rule_version", "procedure_stage"):
        wanted = _text(payload.get(field))
        current = getattr(card, field) or ""
        if wanted.casefold() not in UNKNOWN and current.casefold() not in UNKNOWN and wanted != current:
            return False
    return True


def reusable_cards(user, matter):
    """类案推荐和检索使用同一个可见范围。"""
    return CaseCard.objects.filter(
        firm_id=matter.firm_id, status=CaseCard.PUBLISHED, visible_team_id__in=_user_team_ids(user),
        purpose=PURPOSE, valid_until__gte=timezone.localdate(),
        reuse_allowed=True, identity_checked=True, deidentified=True,
    ).exclude(matter=matter)


def search_analogous(user, matter_id: int, payload: dict | None = None):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "未受理事项不能用于类案推荐", None
    criteria = dict(payload) if isinstance(payload, dict) else {}
    profile = _evidence_profile(matter)
    issue = _text(criteria.get("issue_title"))
    issues = [] if issue else list(Issue.objects.filter(matter=matter).values_list("title", flat=True))
    procedure = _text(criteria.get("procedure_stage")) or (
        MatterStanding.objects.filter(matter=matter).values_list("procedure_status", flat=True).first() or ""
    )
    # One current snapshot per request. References to other cards never outlive this search.
    visible = list(reusable_cards(user, matter))
    results = []
    for card in visible:
        current = criteria
        if not issue:
            matching_issue = next((title for title in issues if _same_issue(title, card.issue_title)), None)
            if matching_issue:
                current = {**criteria, "issue_title": matching_issue}
            elif issues or not (profile["inspection"] and _inspection(card.issue_title)):
                continue
        if _matches_filters(card, current):
            results.append(_compare(card, matter, current, profile, visible, procedure))
    scope = "当前获准案例卡"
    searched_on = timezone.localdate().isoformat()
    if not results:
        return 200, "", {"results": [], "detail": NO_MATCH, "scope": scope, "searched_on": searched_on}
    return 200, "", {
        "results": results,
        "detail": "",
        "scope": scope,
        "searched_on": searched_on,
    }


@transaction.atomic
def adopt_question(user, card_id: int, payload: dict):
    if not isinstance(payload, dict):
        return 400, "请求格式不正确", None
    matter_id = payload.get("matter_id")
    if isinstance(matter_id, str) and matter_id.isdigit():
        matter_id = int(matter_id)
    matter = matter_for_member(user, matter_id) if isinstance(matter_id, int) else None
    if matter is None or matter.status != PotentialMatter.FILED:
        return 404, HIDDEN, None
    if not is_lawyer(user):
        return 403, "采用追问由律师确认", None
    blocked = lock_for_write(matter)
    if blocked:
        return blocked
    if MatterStanding.objects.filter(matter=matter, closed=True).exists():
        return 403, "已关闭的委托不能新增追问", None
    card = CaseCard.objects.select_for_update().filter(pk=card_id).first()
    if card is None or not _can_read_published(user, card):
        return 404, HIDDEN, None
    if matter.id == card.matter_id:
        return 400, "请在新案中采用类案追问", None
    expected = payload.get("card_version")
    if type(expected) is not int or expected != card.version:
        return 409, "请重新检索并核对当前案例卡版本", None
    question = _text(payload.get("question"))
    allowed = list(card.suggested_questions or DEFAULT_QUESTIONS)
    if question not in allowed:
        return 400, "请选择卡片上的追问", None
    # Both the destination matter and the card are locked until the task and its adoption commit.
    adoption = CaseCardAdoption.objects.filter(
        card=card, card_version=card.version, matter=matter, question=question,
    ).first()
    if adoption is None:
        task = WorkTask.objects.create(matter=matter, title=question, kind=WorkTask.CARD_FOLLOWUP)
        adoption = CaseCardAdoption.objects.create(
            card=card, card_version=card.version, matter=matter, question=question, task=task, adopted_by=user,
        )
        record_audit(user, "card.adopt", "采用类案追问并生成本案任务", target_type="matter", target_id=matter.id)
        status = 201
    else:
        status = 200
    return status, "", {
        "task_id": adoption.task_id,
        "question": question,
        "card_id": card.id,
        "card_version": card.version,
        "matter_id": matter.id,
    }


def pending_cards(user) -> list[dict]:
    if not has_role(user, REVIEWER) or user.firm_id is None:
        return []
    rows = CaseCard.objects.filter(firm_id=user.firm_id, status=CaseCard.PENDING).order_by("id")
    return [{"id": card.id, "title": card.title, "kind": "card_review", "record_version": card.record_version} for card in rows]


def card_reminders(matters) -> list[dict]:
    matter_ids = [matter.id for matter in matters]
    reminders = []
    for task in WorkTask.objects.filter(matter_id__in=matter_ids, status=WorkTask.OPEN, kind=WorkTask.CARD_REVIEW).order_by("id"):
        reminders.append({"id": task.id, "title": task.title, "kind": task.kind, "matter_id": task.matter_id})
    return reminders
