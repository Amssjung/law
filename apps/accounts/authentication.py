import hashlib

from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from apps.accounts.models import DeviceSession


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class DeviceSessionAuthentication(BaseAuthentication):
    """Desktop sessions are bearer tokens bound to an enabled device."""

    www_authenticate_header = "Bearer"

    def authenticate(self, request):
        header = request.headers.get("Authorization", "")
        if not header:
            return None
        if not header.startswith("Bearer "):
            raise AuthenticationFailed("会话无效")
        raw = header[7:].strip()
        if not raw:
            raise AuthenticationFailed("会话无效")
        session = (
            DeviceSession.objects.select_related("user", "user__firm", "device")
            .filter(token_hash=hash_token(raw), revoked_at__isnull=True)
            .first()
        )
        if session is None or not session.device.enabled or not session.user.is_active:
            raise AuthenticationFailed("设备已停用或会话无效")
        return (session.user, session)

    def authenticate_header(self, request):
        return self.www_authenticate_header
