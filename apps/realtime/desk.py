"""Only send invalidation signals. All records must be fetched with current permissions."""

import json

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.layers import get_channel_layer
from django.db import transaction

from apps.accounts.authentication import hash_token
from apps.accounts.models import DeviceSession
from apps.practice.access import visible_matters, visible_reviews
from apps.practice.followups import followup_state
from apps.practice.model_gateway import AccessChanged
from apps.practice.retrieval import check_restore
from apps.practice.models import EvidenceLink, MaterialRecord, WorkTask
from config.version import MIN_CLIENT_VERSION, version_at_least


def signal_firm(firm_id):
    def publish():
        layer = get_channel_layer()
        if layer:
            async_to_sync(layer.group_send)(f"desk_{firm_id}", {"type": "desk.check"})

    transaction.on_commit(publish, robust=True)


@database_sync_to_async
def snapshot(**lookup):
    session = DeviceSession.objects.select_related("user", "device").filter(
        **lookup, revoked_at=None, device__enabled=True, user__is_active=True,
    ).first()
    if (not session or not session.user.firm_id or session.user.firm_id != session.device.firm_id
            or session.device.user_id != session.user_id):
        return None
    try:
        check_restore()
    except AccessChanged:
        return None
    user = session.user
    matters = visible_matters(user)
    ids = matters.values("id")
    held = MaterialRecord.objects.filter(firm_id=user.firm_id, matter_id__in=ids, state=MaterialRecord.HELD)
    # Keep only identifiers and revisions in process, never names, drafts or hearing data.
    access = (
        frozenset(matters.values_list("id", flat=True)),
        frozenset(held.values_list("id", flat=True)),
        frozenset(user.groups.values_list("id", flat=True)),
        frozenset(user.memberships.values_list("team_id", flat=True)),
    )
    revisions = (
        followup_state(user, matters),
        frozenset(matters.values_list("id", "status", "updated_at")),
        frozenset(held.values_list("id", "version_number", "parse_status")),
        frozenset(visible_reviews(user).values_list("id", "status")),
        frozenset(WorkTask.objects.filter(matter_id__in=ids).values_list("id", "record_version", "status")),
        frozenset(EvidenceLink.objects.filter(issue__matter_id__in=ids).values_list("id", "record_version")),
    )
    return session.pk, user.firm_id, access, revisions


class DeskConsumer(AsyncWebsocketConsumer):
    group = None
    state = None

    async def connect(self):
        await self.accept()

    async def disconnect(self, code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)
            self.group = None
        self.state = None

    async def receive(self, text_data=None, bytes_data=None):
        try:
            data = json.loads(text_data) if text_data and len(text_data) <= 1024 else None
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return await self.close(4401)
        if self.state is not None:
            if data.get("type") != "check":
                return await self.close(4401)
            await self.desk_check({})
            if self.state:
                await self.send(text_data='{"type":"alive"}')
            return
        version, token = data.get("client_version"), data.get("token")
        if (data.get("type") != "auth" or not isinstance(token, str) or not token or not token.isascii()
                or not isinstance(version, str) or not version.isascii()
                or not version_at_least(version, MIN_CLIENT_VERSION)):
            return await self.close(4401)
        self.state = await snapshot(token_hash=hash_token(token))
        if not self.state:
            return await self.close(4401)
        self.group = f"desk_{self.state[1]}"
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.send(text_data='{"type":"ready"}')
        await self.desk_check({})

    async def desk_check(self, event):
        if self.state is None:
            return
        previous = self.state
        current = await snapshot(pk=previous[0])
        if not current or current[1] != previous[1]:
            await self.disconnect(4401)
            return await self.close(4401)
        self.state = current
        if any(old - new for old, new in zip(previous[2], current[2])):
            await self.send(text_data='{"type":"access_changed"}')
        elif current != previous:
            await self.send(text_data='{"type":"desk_changed"}')
