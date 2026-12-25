"""Hearing sessions, permission gates, pack lookup, and retention rules."""

import json
import re

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.utils import timezone

from apps.accounts.audit import record_audit
from apps.accounts.roles import ASSISTANT, LAWYER
from apps.practice.access import HIDDEN, can_read_material, has_role, matter_for_member
from apps.practice import hearing_search
from apps.practice.hearing_live import append_live, epoch, forget_prompt, live_state, revoke_device, snapshot, wipe
from apps.practice.model_access import active_actor, current_materials
from apps.practice.model_gateway import AccessChanged
from apps.practice.materials import enqueue_material, import_material
from apps.practice.models import (
    Hearing,
    HearingFiling,
    HearingPackItem,
    HearingPermission,
    HearingRecord,
    MaterialPage,
    MaterialRecord,
    PotentialMatter,
)

PERMISSION_FIELDS = (
    "allow_device",
    "allow_input",
    "allow_analysis",
    "allow_temporary",
    "allow_retention",
    "allow_filing",
    "allow_transfer",
)
AUDIO_MARKERS = ("audio/", "audio", ".wav", ".mp3", ".m4a", "麦克风", "录音")


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _hearing_for(user, hearing_id: int, *, lock=False) -> Hearing | None:
    rows = Hearing.objects.select_related("matter", "permission")
    if lock:
        rows = rows.select_for_update(of=("self",))
    hearing = rows.filter(pk=hearing_id).first()
    if hearing is None or matter_for_member(user, hearing.matter_id) is None:
        return None
    return hearing


def _permission(hearing: Hearing) -> HearingPermission:
    permission, _created = HearingPermission.objects.get_or_create(hearing=hearing)
    return permission


def _is_assignee_lawyer(user, matter: PotentialMatter) -> bool:
    return has_role(user, LAWYER) and matter.assignee_id == user.id


def _can_work(user) -> bool:
    return has_role(user, LAWYER) or has_role(user, ASSISTANT)


def permission_payload(permission: HearingPermission) -> dict:
    payload = {field: bool(getattr(permission, field)) for field in PERMISSION_FIELDS}
    payload["basis"] = permission.basis
    payload["record_version"] = permission.record_version
    payload["confirmed"] = permission.confirmed_at is not None
    return payload


def hearing_payload(hearing: Hearing, user) -> dict:
    permission = _permission(hearing)
    retained = permission.allow_retention
    closed = hearing.status == Hearing.CLOSED
    show_live = (
        hearing.status == Hearing.LIVE and not _ready(hearing) and permission.allow_transfer
        and permission.allow_input and (permission.allow_temporary or retained)
    )
    live, generation = live_state(hearing.id) if show_live else ({}, None)
    if not hearing_search.still_current(hearing, live.get("prompt")):
        forget_prompt(hearing.pk, live["prompt"])
        live.update(prompt=None, queue=[])
    records = _records(hearing, permission, user)
    filing_allowed = _filing_allowed(hearing, permission)
    return {
        "id": hearing.id,
        "matter_id": hearing.matter_id,
        "title": hearing.title,
        "status": hearing.status,
        "record_version": hearing.record_version,
        "permissions_confirmed": hearing.permissions_confirmed and not hearing.needs_reconfirm,
        "needs_reconfirm": hearing.needs_reconfirm,
        "permission": permission_payload(permission),
        "epoch": generation,
        "pack": [
            {
                "id": item.id,
                "material_id": item.material_id,
                "page_number": item.page_number,
                "version": item.material.version_number,
                "original_name": item.material.original_name,
            }
            for item in hearing.pack_items.select_related("material").filter(
                approved=True, material__in=current_materials(hearing.matter))
        ],
        "prompt": hearing_search.public_prompt(live.get("prompt")) if permission.allow_analysis and has_role(user, LAWYER) else None,
        "queue": live.get("queue", []) if permission.allow_analysis and _can_work(user) else [],
        "utterances": live.get("utterances", []),
        "notes": live.get("notes", []),
        "records": records,
        "filings": [
            {
                "id": filing.id,
                "material_id": filing.material_id,
                "status": filing.status,
                "original_name": filing.material.original_name,
            }
            for filing in hearing.filings.select_related("material") if filing_allowed
        ],
        "audio_enabled": False,
        "can_file": _is_assignee_lawyer(user, hearing.matter) and filing_allowed,
        "closed_lookup": (not closed) or retained,
    }


def list_hearings(user, matter_id: int):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "立案后才能建立庭次", None
    rows = Hearing.objects.filter(matter=matter).values("id", "title", "status", "record_version")
    return 200, "", {"results": list(rows)}


@transaction.atomic
def create_hearing(user, matter_id: int, payload: dict):
    matter = matter_for_member(user, matter_id)
    if matter is None:
        return 404, HIDDEN, None
    if matter.status != PotentialMatter.FILED:
        return 403, "立案后才能建立庭次", None
    from apps.practice.fulfillment import lock_for_write

    blocked = lock_for_write(matter)
    if blocked is not None:
        return blocked
    if not _can_work(user):
        return 403, "当前身份不能建立庭次", None
    title = _text(payload.get("title")) or "本次开庭"
    with transaction.atomic():
        hearing = Hearing.objects.create(matter=matter, title=title[:120], created_by=user)
        HearingPermission.objects.create(hearing=hearing)
        record_audit(user, "hearing.create", "建立庭次", target_type="hearing", target_id=hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 201, "", hearing_payload(hearing, user)


@transaction.atomic
def get_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    return 200, "", hearing_payload(hearing, user)


@transaction.atomic
def confirm_permissions(user, hearing_id: int, payload: dict):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if not _can_work(user):
        return 403, "当前身份不能确认庭审许可", None
    if hearing.status == Hearing.CLOSED:
        return 400, "庭次已经结束", None
    missing = [field for field in PERMISSION_FIELDS if field not in payload or not isinstance(payload.get(field), bool)]
    if missing:
        return 400, "请分别确认设备、输入源、分析、临时处理、留存、入卷和外传许可", None
    basis = _text(payload.get("basis"))
    if not basis:
        return 400, "请填写许可依据", None
    expected = payload.get("record_version")
    permission = _permission(hearing)
    if type(expected) is not int or expected != permission.record_version:
        return 409, "许可已经更新，请重新核对", None
    for field in PERMISSION_FIELDS:
        setattr(permission, field, payload[field])
    permission.basis = basis[:200]
    permission.confirmed_by = user
    permission.confirmed_at = timezone.now()
    permission.record_version += 1
    permission.save()
    hearing.permissions_confirmed = True
    hearing.needs_reconfirm = False
    hearing.record_version += 1
    hearing.save(update_fields=["permissions_confirmed", "needs_reconfirm", "record_version"])
    wipe(hearing.id)
    record_audit(user, "hearing.permission", "确认庭审许可", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


def add_pack_item(user, hearing_id: int, payload: dict):
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return 404, HIDDEN, None
    if not _can_work(user):
        return 403, "当前身份不能整理庭前材料", None
    material_id = payload.get("material_id")
    page_number = payload.get("page_number")
    if type(material_id) is not int or type(page_number) is not int or page_number < 1:
        return 400, "请选择材料和页码", None
    material = current_materials(hearing.matter).filter(pk=material_id).first()
    if material is None or not can_read_material(user, material) or material.matter_id != hearing.matter_id:
        return 404, HIDDEN, None
    page = MaterialPage.objects.filter(material=material, page_number=page_number, status=MaterialPage.EXTRACTED).first()
    if page is None:
        return 400, "这一页还不能调阅", None
    HearingPackItem.objects.get_or_create(
        hearing=hearing,
        material=material,
        page_number=page_number,
        defaults={"approved": True},
    )
    record_audit(user, "hearing.pack", "加入庭前材料", target_type="hearing", target_id=hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


def _ready(hearing: Hearing) -> tuple[int, str] | None:
    permission = _permission(hearing)
    if not hearing.permissions_confirmed or hearing.needs_reconfirm:
        return 403, "复庭前请重新核对许可" if hearing.needs_reconfirm else "请先分别确认庭审许可"
    if not permission.allow_device:
        return 403, "设备未获准使用"
    return None


@transaction.atomic
def open_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    blocked = _ready(hearing)
    if blocked:
        return blocked[0], blocked[1], None
    if hearing.status == Hearing.CLOSED:
        return 400, "庭次已经结束", None
    hearing.status = Hearing.LIVE
    hearing.record_version += 1
    hearing.save(update_fields=["status", "record_version"])
    record_audit(user, "hearing.open", "开始庭审回放", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


@transaction.atomic
def recess_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if hearing.status != Hearing.LIVE:
        return 400, "当前不在开庭中", None
    wipe(hearing.pk)
    hearing.status = Hearing.RECESSED
    hearing.needs_reconfirm = True
    hearing.permissions_confirmed = False
    hearing.record_version += 1
    hearing.save(update_fields=["status", "needs_reconfirm", "permissions_confirmed", "record_version"])
    record_audit(user, "hearing.recess", "休庭暂停", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


@transaction.atomic
def resume_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if hearing.status != Hearing.RECESSED:
        return 400, "当前不是休庭状态", None
    if hearing.needs_reconfirm or not hearing.permissions_confirmed:
        return 403, "复庭前请重新核对许可", None
    blocked = _ready(hearing)
    if blocked:
        return blocked[0], blocked[1], None
    hearing.status = Hearing.LIVE
    hearing.record_version += 1
    hearing.save(update_fields=["status", "record_version"])
    record_audit(user, "hearing.resume", "复庭继续", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


@transaction.atomic
def close_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    hearing.status = Hearing.CLOSED
    hearing.record_version += 1
    hearing.save(update_fields=["status", "record_version"])
    wipe(hearing.id)
    record_audit(user, "hearing.close", "闭庭清理临时内容", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


def _looks_like_audio(payload: dict) -> bool:
    blob = " ".join(str(payload.get(key) or "") for key in ("kind", "content_type", "source", "filename")).lower()
    return any(marker in blob for marker in AUDIO_MARKERS)


def _validate_input(hearing, user, session, payload, *, lookup=False):
    if not _can_work(user) or (lookup and not has_role(user, LAWYER)) or not active_actor(user, session):
        return 403, "当前身份不能使用该庭审功能", None
    permission = _permission(hearing)
    if not (permission.allow_temporary or permission.allow_retention):
        return 403, "临时处理和留存均未获准", None
    if lookup and (hearing.status != Hearing.LIVE or _ready(hearing) or not permission.allow_transfer
                   or not permission.allow_input or not permission.allow_analysis):
        return 403, "本庭未获准进行发言检索", None
    if (type(payload.get("record_version")) is not int or payload["record_version"] != hearing.record_version
            or payload.get("epoch") != epoch(hearing.id)):
        return 409, "庭次或许可已变化，请重新打开", None
    if (not _text(payload.get("body")) or len(payload["body"]) > 2000
            or not isinstance(payload.get("speaker", ""), str) or len(payload.get("speaker", "")) > 80
            or re.search(r"[\x00\ud800-\udfff]", payload["body"] + payload.get("speaker", ""))):
        return 400, "请核对发言、手记或问题的长度", None
    return None


def _review(hearing, user, session, body, expected):
    try:
        result = hearing_search.review(hearing, user, session, body, build_prompt)
    except AccessChanged as change:
        return None, change.response
    current = _hearing_for(user, hearing.pk)
    if not current or not _can_work(user):
        return None, (404, HIDDEN, None)
    if (current.status != Hearing.LIVE or current.record_version != hearing.record_version
            or permission_payload(current.permission) != permission_payload(hearing.permission)
            or _ready(current) or epoch(hearing.pk) != expected):
        return None, (409, "庭次或许可已变化，请重新打开", None)
    return result, None


@transaction.atomic
def lookup(user, hearing_id, payload, session):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if not hearing:
        return 404, HIDDEN, None
    if set(payload) != {"body", "record_version", "epoch"}:
        return 400, "请核对检索参数", None
    error = _validate_input(hearing, user, session, payload, lookup=True)
    if error:
        return error
    result, error = _review(hearing, user, session, payload["body"], payload["epoch"])
    if error:
        return error
    if not has_role(user, LAWYER):
        return 403, "律师权限已变化", None
    return 200, "", hearing_search.public_prompt(result)


def _filing_allowed(hearing, permission):
    return permission.allow_filing and permission.allow_transfer and not _ready(hearing)


def _records(hearing, permission, user):
    if not permission.allow_retention or not permission.allow_transfer or _ready(hearing):
        return []
    lawyer = has_role(user, LAWYER)
    return [
        {"id": row.id, "kind": row.kind, "body": row.body, "speaker": row.speaker}
        for row in hearing.records.all()
        if (row.kind not in (HearingRecord.PROMPT, HearingRecord.QUEUE)
            or (permission.allow_analysis and (lawyer or row.kind == HearingRecord.QUEUE)))
    ]


def build_prompt(utterance: str, pages: list[dict]) -> dict:
    text = utterance or ""
    citations = []
    receipt = next((page for page in pages if "第二批" in page["text"]
                    and ("已收到第二批" in page["text"] or "签收记载" in page["text"])), None)
    compact = re.sub(r"\s+", "", text)
    if "第二批" in compact and re.search(r"(?:从未|未曾|从来没(?:有)?|没(?:有)?|未)收(?:到|货)", compact):
        email = next((page for page in pages if "第二批" in page["text"] and "邮件" in page["text"]
                      and ("包装破损" in page["text"] or "到货后" in page["text"])), None)
        if email:
            citations.append(email["locator"])
        if receipt:
            citations.append(receipt["locator"])
        headline = "发言涉及第二批货是否收到。请核对发言人、原文和对应批次。"
        detail = "请核对订单号和批次，暂不能断定前后矛盾。这句话不能自动认定为自认。"
        queue = "核对邮件中的到货记载与签收单是否指向同一批次"
    elif "签收" in text and "验收" in text:
        draft = next((page for page in pages if "检验记录" in page["text"]
                      and ("草稿" in page["text"] or "无双方签字" in page["text"])), None)
        signed = next((page for page in pages if "检验记录" in page["text"]
                       and re.search(r"已签署|双方签字确认|检验记录[（(]签署版", page["text"])
                       and "草稿" not in page["text"]), None)
        if receipt:
            citations.append(receipt["locator"])
        if draft:
            citations.append(draft["locator"])
        headline = "先区分收到货物与质量验收。签收单说明交付经过。"
        detail = "质量验收需结合合同、检验记录和异议邮件。未核实签署版之前，不能把草稿说成双方确认的结论。"
        if signed:
            citations.append(signed["locator"])
        if draft and not signed:
            detail += " 本次展示的片段缺少签署版，请查阅完整材料包。"
        queue = "核对检验记录是否有签署版，以及签收人是否获得收货授权"
    else:
        headline = "请对照已核准的庭前材料核对该发言。"
        detail = "发言人、金额或否定词尚未核清前，不据此生成确定性结论。"
        queue = "核对发言人和对应材料"

    return {
        "headline": headline,
        "detail": detail,
        "citations": citations,
        "queue": queue,
    }


def _persist(hearing: Hearing, kind: str, body: str, user, speaker: str = "") -> None:
    HearingRecord.objects.create(hearing=hearing, kind=kind, body=body, speaker=speaker[:80], created_by=user)


def _publish(hearing, user, session, expected, collection, body, speaker="", prompt=None):
    # 仅在留存、审计及最后一次复查成功后更新进程内状态。不能在断线后重建上一轮的发言。
    current = _hearing_for(user, hearing.pk)
    if not current or not active_actor(user, session) or not _can_work(user):
        transaction.set_rollback(True)
        return 404, HIDDEN, None
    if (current.status != Hearing.LIVE or current.record_version != hearing.record_version
            or permission_payload(current.permission) != permission_payload(hearing.permission)
            or _ready(current) or not hearing_search.still_current(current, prompt)
            or not append_live(current.pk, session.device_id, collection, {"body": body, "speaker": speaker},
                               prompt, expected=expected)):
        transaction.set_rollback(True)
        return 409, "庭次、连接或依据已变化，请重新打开", None
    _broadcast(current.pk)
    return 200, "", hearing_payload(current, user)


@transaction.atomic
def receive_utterance(user, hearing_id: int, payload: dict, session):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if _looks_like_audio(payload):
        return 403, "首版不采集音频", None
    blocked = _ready(hearing)
    if blocked:
        return blocked[0], blocked[1], None
    permission = _permission(hearing)
    if not permission.allow_transfer:
        return 403, "未允许把发言传回律所，不建立内容流", None
    if not permission.allow_input:
        return 403, "输入源未获准，不能接收发言", None
    if hearing.status == Hearing.RECESSED:
        return 403, "休庭期间暂停采集", None
    if hearing.status != Hearing.LIVE:
        return 403, "开庭后才能回放发言", None
    body = _text(payload.get("body"))
    speaker = _text(payload.get("speaker"))
    if not body:
        return 400, "请提供发言原文", None
    error = _validate_input(hearing, user, session, payload)
    if error:
        return error
    expected = payload["epoch"]
    prompt = None
    if permission.allow_analysis:
        prompt, error = _review(hearing, user, session, body, expected)
        if error:
            return error
    if permission.allow_retention:
        _persist(hearing, HearingRecord.UTTERANCE, body, user, speaker)
        if prompt:
            _persist(hearing, HearingRecord.PROMPT, prompt["headline"] + " " + prompt["detail"], user)
            _persist(hearing, HearingRecord.QUEUE, prompt["queue"], user, speaker)
    record_audit(user, "hearing.utterance", "收到获准发言", target_type="hearing", target_id=hearing.id)
    return _publish(hearing, user, session, expected, "utterances", body, speaker, prompt)


@transaction.atomic
def receive_note(user, hearing_id: int, payload: dict, session):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if _looks_like_audio(payload):
        return 403, "首版不采集音频", None
    blocked = _ready(hearing)
    if blocked:
        return blocked[0], blocked[1], None
    permission = _permission(hearing)
    if not permission.allow_input:
        return 403, "输入源未获准，不能记录手记", None
    if hearing.status == Hearing.RECESSED:
        return 403, "休庭期间暂停采集", None
    if hearing.status != Hearing.LIVE:
        return 403, "开庭后才能记录手记", None
    body = _text(payload.get("body"))
    if not body:
        return 400, "请填写手记", None
    if not permission.allow_transfer:
        return 403, "禁止回传，手记仅可在本机处理", None
    error = _validate_input(hearing, user, session, payload)
    if error:
        return error
    expected = payload["epoch"]
    if permission.allow_retention:
        _persist(hearing, HearingRecord.NOTE, body, user)
    record_audit(user, "hearing.note", "记录庭审手记", target_type="hearing", target_id=hearing.id)
    return _publish(hearing, user, session, expected, "notes", body)


def transcript_access(user, hearing_id):
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return 404, HIDDEN, None
    if not _can_work(user) or not _filing_allowed(hearing, _permission(hearing)):
        return 403, "本庭未允许提交正式笔录", None
    return None


@transaction.atomic
def receive_transcript(user, hearing_id: int, upload, request_id: str, *, session=None):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    permission = _permission(hearing)
    if not _can_work(user) or not _filing_allowed(hearing, permission):
        return 403, "未获准入卷，不能提交正式笔录", None
    status, detail, receipt = import_material(user, hearing.matter_id, upload, request_id, None,
                                              hearing=hearing, session=session)
    if status not in {200, 201} or receipt is None:
        return status, detail, receipt
    filing, created = HearingFiling.objects.get_or_create(
        hearing=hearing,
        material_id=receipt["id"],
        defaults={"status": HearingFiling.PENDING},
    )
    if created:
        _broadcast(hearing.id)
        record_audit(user, "hearing.transcript", "接收正式笔录", target_type="hearing", target_id=hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    payload = hearing_payload(hearing, user)
    payload["transcript"] = {"id": filing.id, "material_id": filing.material_id, "status": filing.status}
    return 200, "", payload


@transaction.atomic
def file_transcript(user, hearing_id: int, payload: dict):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    if not _is_assignee_lawyer(user, hearing.matter):
        return 403, "只有承办律师可以核准入卷", None
    permission = _permission(hearing)
    if not _filing_allowed(hearing, permission):
        return 403, "未获准入卷的内容不能写入卷宗", None
    from apps.practice.fulfillment import lock_for_write

    blocked = lock_for_write(hearing.matter)
    if blocked:
        return blocked
    filing_id = payload.get("filing_id")
    filing = HearingFiling.objects.select_for_update().select_related("material").filter(
        pk=filing_id, hearing=hearing, material__matter=hearing.matter,
    ).first()
    if filing is None:
        return 404, HIDDEN, None
    if filing.status != HearingFiling.PENDING:
        return 409, "笔录已核准，请刷新庭次", None
    if filing.material.state != MaterialRecord.PENDING_FILING:
        return 409, "笔录状态已变化，请重新核对", None
    filing.material.state = MaterialRecord.HELD
    filing.material.save(update_fields=["state"])
    enqueue_material(filing.material)
    filing.status = HearingFiling.FILED
    filing.reviewed_by = user
    filing.filed_at = timezone.now()
    filing.save(update_fields=["status", "reviewed_by", "filed_at"])
    _broadcast(hearing.id)
    record_audit(user, "hearing.file", "核准正式笔录入卷", target_type="hearing", target_id=hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


def list_records(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return 404, HIDDEN, None
    permission = _permission(hearing)
    if _ready(hearing) or not permission.allow_transfer:
        return 403, "当前许可不允许回查", None
    if hearing.status == Hearing.CLOSED and not permission.allow_retention:
        return 403, "闭庭后不能回查", None
    if not permission.allow_retention:
        if (hearing.status != Hearing.LIVE or _ready(hearing) or not permission.allow_transfer
                or not permission.allow_input or not permission.allow_temporary):
            return 403, "当前不能回查临时内容", None
        live = snapshot(hearing.id)
        return 200, "", {"results": live.get("utterances") or [], "temporary": True}
    return 200, "", {"results": _records(hearing, permission, user), "temporary": False}


def export_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return 404, HIDDEN, None
    permission = _permission(hearing)
    if not _filing_allowed(hearing, permission):
        return 403, "未获准入卷的内容不能导出到卷宗", None
    filed = [
        {"material_id": filing.material_id, "original_name": filing.material.original_name}
        for filing in hearing.filings.select_related("material")
        if filing.status == HearingFiling.FILED and filing.material.state == MaterialRecord.HELD
    ]
    return 200, "", {"results": filed}


def revoke_hearing_device(device_id: int) -> None:
    affected, channels = revoke_device(device_id)
    layer = get_channel_layer()
    if layer is not None:
        for channel in channels:
            async_to_sync(layer.send)(channel, {"type": "hearing.revoked"})
    for hearing_id in affected:
        _broadcast(hearing_id)


def _broadcast(hearing_id: int) -> None:
    transaction.on_commit(lambda: _send_change(hearing_id))


def _send_change(hearing_id: int) -> None:
    layer = get_channel_layer()
    if layer is None:
        return
    async_to_sync(layer.group_send)(
        f"hearing_{hearing_id}",
        {"type": "hearing.changed", "hearing_id": hearing_id},
    )


def session_allowed(user, hearing_id: int) -> tuple[bool, str]:
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return False, HIDDEN
    permission = _permission(hearing)
    if not permission.allow_device:
        return False, "设备未获准使用"
    if not permission.allow_transfer:
        return False, "未允许把发言传回律所，不建立内容流"
    if hearing.status == Hearing.CLOSED:
        return False, "庭次已经结束"
    return True, ""


def public_change_signal(hearing_id: int) -> str:
    return json.dumps({"type": "hearing_changed", "hearing_id": hearing_id}, ensure_ascii=False)
