import secrets

from django.contrib.auth import authenticate
from django.utils import timezone

from apps.accounts.authentication import hash_token
from apps.accounts.models import Device, DeviceSession
from apps.practice.access import DEVICE_KEY_RE


def login_device(username: str, password: str, device_key: str) -> tuple[int, str, dict | None]:
    if not username or not password:
        return 403, "账号或密码不正确", None
    user = authenticate(username=username, password=password)
    if user is None or not user.is_active:
        return 403, "账号或密码不正确", None
    if not DEVICE_KEY_RE.fullmatch(device_key):
        return 403, "这台设备尚未登记", None
    device = Device.objects.filter(device_key=device_key, user=user).select_related("firm").first()
    if device is None:
        return 403, "这台设备尚未登记", None
    if not device.enabled:
        return 403, "设备已停用", None
    # 同一登记设备重新登录时，不能继承上次未正常断开的当庭临时内容。
    from apps.practice.hearing import revoke_hearing_device

    revoke_hearing_device(device.pk)
    raw = secrets.token_urlsafe(32)
    DeviceSession.objects.create(device=device, user=user, token_hash=hash_token(raw))
    return (
        200,
        "",
        {
            "token": raw,
            "username": user.username,
            "display_name": user.display_name or user.username,
            "firm": user.firm.name if user.firm_id else "",
            "roles": list(user.groups.order_by("name").values_list("name", flat=True)),
        },
    )


def revoke_device_sessions(device: Device) -> None:
    DeviceSession.objects.filter(device=device, revoked_at__isnull=True).update(revoked_at=timezone.now())
    from apps.practice.hearing import revoke_hearing_device

    revoke_hearing_device(device.pk)


def revoke_user_sessions(user) -> None:
    devices = list(Device.objects.filter(user=user))
    DeviceSession.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
    from apps.practice.hearing import revoke_hearing_device

    for device in devices:
        revoke_hearing_device(device.pk)
