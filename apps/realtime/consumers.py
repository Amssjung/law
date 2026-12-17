import json

from channels.generic.websocket import AsyncWebsocketConsumer

from config.version import SERVICE_VERSION


class SessionConsumer(AsyncWebsocketConsumer):
    """M0 session socket. Anonymous callers are rejected and nothing is stored."""

    async def connect(self):
        user = self.scope.get("user")
        if user is None or not getattr(user, "is_authenticated", False):
            await self.close(code=4401)
            return
        await self.accept()
        await self.send(
            text_data=json.dumps(
                {"type": "ready", "service_version": SERVICE_VERSION},
                ensure_ascii=False,
            )
        )

    async def receive(self, text_data=None, bytes_data=None):
        await self.send(
            text_data=json.dumps(
                {"type": "ignored", "service_version": SERVICE_VERSION},
                ensure_ascii=False,
            )
        )
