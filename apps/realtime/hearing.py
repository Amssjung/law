import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from apps.accounts.authentication import hash_token
from apps.accounts.models import DeviceSession
from apps.practice.hearing import public_change_signal, session_allowed
from apps.practice.hearing_live import forget_connection, remember_connection
from config.version import MIN_CLIENT_VERSION, version_at_least


class HearingConsumer(AsyncWebsocketConsumer):
    """Authorized hearing socket. Content stays off the wire; clients refetch after a change signal."""

    async def connect(self):
        self.hearing_id = int(self.scope["url_route"]["kwargs"]["hearing_id"])
        self.session_id = None
        self.joined = False
        await self.accept()

    async def disconnect(self, code):
        if getattr(self, "joined", False):
            self.joined = False
            self.session_id = None
            forget_connection(self.hearing_id, self.channel_name)
            await self.channel_layer.group_discard(f"hearing_{self.hearing_id}", self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if bytes_data:
            await self.close(code=4403)
            return
        try:
            payload = json.loads(text_data or "")
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({"type": "error", "detail": "请求格式不正确"}, ensure_ascii=False))
            return
        if not isinstance(payload, dict):
            await self.send(text_data=json.dumps({"type": "error", "detail": "请求格式不正确"}, ensure_ascii=False))
            return
        if payload.get("type") == "auth":
            await self._authenticate(payload)
            return
        if self.session_id is None:
            await self.close(code=4401)
            return
        allowed, detail = await database_sync_to_async(_still_allowed)(self.session_id, self.hearing_id)
        if not allowed:
            await self.send(text_data=json.dumps({"type": "error", "detail": detail}, ensure_ascii=False))
            await self.hearing_revoked({})
            return
        if payload.get("type") == "check":
            await self.send(text_data=json.dumps({"type": "checked"}))
            return
        await self.send(text_data=public_change_signal(self.hearing_id))

    async def hearing_changed(self, event):
        if self.session_id is None:
            return
        allowed, _detail = await database_sync_to_async(_still_allowed)(self.session_id, self.hearing_id)
        if not allowed:
            await self.hearing_revoked(event)
            return
        await self.send(text_data=public_change_signal(self.hearing_id))

    async def hearing_revoked(self, event):
        if self.joined:
            await self.disconnect(4403)
            await self.close(code=4403)

    async def _authenticate(self, payload):
        if self.joined:
            await self.close(code=4403)
            return
        client = payload.get("client_version") if isinstance(payload.get("client_version"), str) else ""
        token = payload.get("token") if isinstance(payload.get("token"), str) else ""
        if not version_at_least(client, MIN_CLIENT_VERSION):
            await self.close(code=4403)
            return
        session = await database_sync_to_async(_session_from_token)(token)
        if session is None:
            await self.close(code=4401)
            return
        allowed, detail = await database_sync_to_async(session_allowed)(session.user, self.hearing_id)
        if not allowed:
            await self.send(text_data=json.dumps({"type": "error", "detail": detail}, ensure_ascii=False))
            await self.close(code=4403)
            return
        self.session_id = session.pk
        await self.channel_layer.group_add(f"hearing_{self.hearing_id}", self.channel_name)
        remember_connection(self.hearing_id, self.channel_name, session.device_id)
        self.joined = True
        await self.send(text_data=json.dumps({"type": "ready", "hearing_id": self.hearing_id}, ensure_ascii=False))


def _session_from_token(raw: str):
    if not raw:
        return None
    session = (
        DeviceSession.objects.select_related("user", "device")
        .filter(token_hash=hash_token(raw), revoked_at__isnull=True)
        .first()
    )
    if session is None or not session.device.enabled or not session.user.is_active:
        return None
    return session


def _still_allowed(session_id, hearing_id):
    session = DeviceSession.objects.select_related("user").filter(
        pk=session_id, revoked_at__isnull=True, device__enabled=True, user__is_active=True,
    ).first()
    if session is None:
        return False, "会话已失效"
    return session_allowed(session.user, hearing_id)
