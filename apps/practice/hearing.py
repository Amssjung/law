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
from apps.practice.hearing_live import append_live, revoke_device, snapshot, wipe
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
LOCATOR_RE = re.compile(r"证据\s*(\d+)")
PAGE_RE = re.compile(r"第\s*(\d+)\s*页")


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
    live = snapshot(hearing.id) if show_live else {}
    records = []
    if retained:
        records = [
            {"id": row.id, "kind": row.kind, "body": row.body, "speaker": row.speaker}
            for row in hearing.records.all()
            if row.kind != HearingRecord.PROMPT or has_role(user, LAWYER)
        ]
    return {
        "id": hearing.id,
        "matter_id": hearing.matter_id,
        "title": hearing.title,
        "status": hearing.status,
        "record_version": hearing.record_version,
        "permissions_confirmed": hearing.permissions_confirmed and not hearing.needs_reconfirm,
        "needs_reconfirm": hearing.needs_reconfirm,
        "permission": permission_payload(permission),
        "pack": [
            {
                "id": item.id,
                "material_id": item.material_id,
                "page_number": item.page_number,
                "original_name": item.material.original_name,
            }
            for item in hearing.pack_items.select_related("material").filter(material__state=MaterialRecord.HELD)
        ],
        "prompt": live.get("prompt") if permission.allow_analysis and has_role(user, LAWYER) else None,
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
            for filing in hearing.filings.select_related("material")
        ],
        "audio_enabled": False,
        "can_file": _is_assignee_lawyer(user, hearing.matter) and permission.allow_filing,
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


def get_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id)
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
    reduced = any(getattr(permission, field) and not payload[field] for field in PERMISSION_FIELDS)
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
    if reduced or not (permission.allow_temporary or permission.allow_retention):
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
    if not isinstance(material_id, int) or not isinstance(page_number, int) or page_number < 1:
        return 400, "请选择材料和页码", None
    material = MaterialRecord.objects.filter(pk=material_id).first()
    if material is None or not can_read_material(user, material) or material.matter_id != hearing.matter_id:
        return 404, HIDDEN, None
    page = MaterialPage.objects.filter(material=material, page_number=page_number).first()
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


def _pack_pages(hearing: Hearing) -> list[dict]:
    pages = []
    for item in hearing.pack_items.select_related("material").filter(approved=True, material__state=MaterialRecord.HELD):
        page = MaterialPage.objects.filter(material=item.material, page_number=item.page_number).first()
        if page is None:
            continue
        text = page.text or ""
        locator = _locator(text, item.page_number)
        pages.append(
            {
                "material_id": item.material_id,
                "page_number": item.page_number,
                "text": text,
                "locator": locator,
                "name": item.material.original_name,
            }
        )
    return pages


def _locator(text: str, page_number: int) -> str:
    evidence = LOCATOR_RE.search(text or "")
    page = PAGE_RE.search(text or "")
    if evidence and page:
        return f"证据 {evidence.group(1)} 第 {page.group(1)} 页"
    if evidence:
        return f"证据 {evidence.group(1)} 第 {page_number} 页"
    return f"第 {page_number} 页"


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
        headline = "对方称从未收到第二批货。请对照已核准材料中的邮件和签收单。"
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
            detail += " 庭前材料包中的检验记录缺少签署版。"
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


@transaction.atomic
def receive_utterance(user, hearing_id: int, payload: dict, device_id: int):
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
    prompt = build_prompt(body, _pack_pages(hearing)) if permission.allow_analysis else None
    if permission.allow_temporary or permission.allow_retention:
        append_live(hearing.id, device_id, "utterances", {"body": body, "speaker": speaker}, prompt)
    if permission.allow_retention:
        _persist(hearing, HearingRecord.UTTERANCE, body, user, speaker)
        if prompt:
            _persist(hearing, HearingRecord.PROMPT, prompt["headline"] + " " + prompt["detail"], user)
            _persist(hearing, HearingRecord.QUEUE, prompt["queue"], user, speaker)
    record_audit(user, "hearing.utterance", "收到获准发言", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    payload_out = hearing_payload(hearing, user)
    if prompt and not permission.allow_temporary and not permission.allow_retention:
        payload_out["prompt"] = prompt if has_role(user, LAWYER) else None
        payload_out["queue"] = [{"body": prompt["queue"], "speaker": speaker}] if _can_work(user) else []
    return 200, "", payload_out


@transaction.atomic
def receive_note(user, hearing_id: int, payload: dict, device_id: int):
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
    if permission.allow_temporary or permission.allow_retention:
        append_live(hearing.id, device_id, "notes", {"body": body, "speaker": ""})
    if permission.allow_retention:
        _persist(hearing, HearingRecord.NOTE, body, user)
    record_audit(user, "hearing.note", "记录庭审手记", target_type="hearing", target_id=hearing.id)
    _broadcast(hearing.id)
    hearing = Hearing.objects.select_related("matter", "permission").get(pk=hearing.pk)
    return 200, "", hearing_payload(hearing, user)


@transaction.atomic
def receive_transcript(user, hearing_id: int, upload, request_id: str):
    hearing = _hearing_for(user, hearing_id, lock=True)
    if hearing is None:
        return 404, HIDDEN, None
    permission = _permission(hearing)
    if not permission.allow_filing:
        return 403, "未获准入卷，不能提交正式笔录", None
    status, detail, receipt = import_material(user, hearing.matter_id, upload, request_id, None, hearing=hearing)
    if status not in {200, 201} or receipt is None:
        return status, detail, receipt
    filing, _created = HearingFiling.objects.get_or_create(
        hearing=hearing,
        material_id=receipt["id"],
        defaults={"status": HearingFiling.PENDING},
    )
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
    if not permission.allow_filing:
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
    if hearing.status == Hearing.CLOSED and not permission.allow_retention:
        return 403, "闭庭后不能回查", None
    if not permission.allow_retention:
        if (hearing.status != Hearing.LIVE or _ready(hearing) or not permission.allow_transfer
                or not permission.allow_input or not permission.allow_temporary):
            return 403, "当前不能回查临时内容", None
        live = snapshot(hearing.id)
        return 200, "", {"results": live.get("utterances") or [], "temporary": True}
    return 200, "", {
        "results": [
            {"id": row.id, "kind": row.kind, "body": row.body, "speaker": row.speaker}
            for row in hearing.records.all()
            if row.kind != HearingRecord.PROMPT or has_role(user, LAWYER)
        ],
        "temporary": False,
    }


def export_hearing(user, hearing_id: int):
    hearing = _hearing_for(user, hearing_id)
    if hearing is None:
        return 404, HIDDEN, None
    permission = _permission(hearing)
    if not permission.allow_filing:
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
