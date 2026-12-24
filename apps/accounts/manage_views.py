import http.client
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.audit import record_audit
from apps.accounts.models import AuditEvent, Device, LawFirm, Team, TeamMembership, User
from apps.accounts.roles import ADMIN, ASSIGNABLE_ROLES
from apps.accounts.session import revoke_device_sessions, revoke_user_sessions
from apps.practice.access import DEVICE_KEY_RE
from apps.practice.models import PartyAlias


def manage_only(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.groups.filter(name=ADMIN).exists():
            return render(request, "manage/forbidden.html", status=403)
        return view(request, *args, **kwargs)

    return wrapped


def _firm_users(user):
    return User.objects.filter(firm_id=user.firm_id).prefetch_related("groups").order_by("username")


def _context(request, **extra):
    payload = {
        "users": _firm_users(request.user),
        "teams": Team.objects.filter(firm_id=request.user.firm_id).prefetch_related("memberships__user"),
        "roles": ASSIGNABLE_ROLES,
        "devices": Device.objects.filter(firm_id=request.user.firm_id).select_related("user"),
        "events": AuditEvent.objects.filter(firm_id=request.user.firm_id).select_related("actor")[:50],
    }
    payload.update(extra)
    return payload


@manage_only
def members(request):
    return render(request, "manage/members.html", _context(request))


@manage_only
@require_POST
def member_create(request):
    username = str(request.POST.get("username", "")).strip()
    display_name = str(request.POST.get("display_name", "")).strip()
    password = str(request.POST.get("password", ""))
    role_name = str(request.POST.get("role", "")).strip()
    error = None
    if not username or len(username) > 150:
        error = "请填写成员账号"
    elif User.objects.filter(username=username).exists():
        error = "这个账号已经存在"
    elif not password:
        error = "请填写初始密码"
    elif role_name and role_name not in ASSIGNABLE_ROLES:
        error = "只能分配既定角色"
    if error:
        return render(request, "manage/members.html", _context(request, error=error), status=400)
    member = User.objects.create_user(username=username, password=password)
    member.firm_id = request.user.firm_id
    member.display_name = display_name[:100]
    member.is_staff = False
    member.is_superuser = False
    member.save(update_fields=["firm", "display_name", "is_staff", "is_superuser"])
    if role_name:
        group, _created = Group.objects.get_or_create(name=role_name)
        member.groups.add(group)
    record_audit(request.user, "member.create", "登记成员")
    messages.success(request, "已登记成员")
    return redirect("manage-members")


def _lock_firm_admin(user):
    # Serialize account and role changes under the same firm lock.
    LawFirm.objects.select_for_update().get(pk=user.firm_id)
    return User.objects.filter(pk=user.pk, firm_id=user.firm_id, is_active=True, groups__name=ADMIN).exists()


def _last_admin(member):
    return member.is_active and member.groups.filter(name=ADMIN).exists() and not User.objects.filter(
        firm_id=member.firm_id, groups__name=ADMIN, is_active=True,
    ).exclude(pk=member.pk).exists()


@manage_only
@require_POST
@transaction.atomic
def member_toggle(request, user_id: int):
    if not _lock_firm_admin(request.user):
        return render(request, "manage/forbidden.html", status=403)
    member = User.objects.filter(pk=user_id, firm_id=request.user.firm_id).first()
    if member is None:
        return render(request, "manage/members.html", _context(request, error="没有这位成员"), status=404)
    enable = request.POST.get("action") == "enable"
    if not enable:
        if member.id == request.user.id:
            return render(request, "manage/members.html", _context(request, error="不能停用当前登录的管理员"), status=400)
        if _last_admin(member):
            return render(request, "manage/members.html", _context(request, error="至少保留一名启用的管理员"), status=400)
        member.is_active = False
        member.save(update_fields=["is_active"])
        revoke_user_sessions(member)
        record_audit(request.user, "member.disable", "停用账号")
        messages.success(request, "已停用账号")
    else:
        member.is_active = True
        member.save(update_fields=["is_active"])
        record_audit(request.user, "member.enable", "启用账号")
        messages.success(request, "已启用账号")
    return redirect("manage-members")


@manage_only
def teams(request):
    return render(request, "manage/teams.html", _context(request))


@manage_only
@require_POST
@transaction.atomic
def team_create(request):
    if not _lock_firm_admin(request.user):
        return render(request, "manage/forbidden.html", status=403)
    team = Team(
        firm_id=request.user.firm_id,
        name=request.POST.get("name", "").strip(),
        slug=request.POST.get("slug", "").strip(),
    )
    try:
        team.full_clean()
    except ValidationError:
        return render(request, "manage/teams.html", _context(
            request, error="请填写团队名称和本所唯一的团队标识，仅使用字母、数字、短横线或下划线",
        ), status=400)
    team.save()
    record_audit(request.user, "team.create", "创建团队", target_type="team", target_id=team.id)
    return redirect("manage-teams")


@manage_only
@require_POST
def team_member(request):
    team = Team.objects.filter(pk=request.POST.get("team_id"), firm_id=request.user.firm_id).first()
    member = User.objects.filter(pk=request.POST.get("user_id"), firm_id=request.user.firm_id).first()
    if team is None or member is None:
        return render(request, "manage/teams.html", _context(request, error="只能调整本所团队"), status=400)
    if request.POST.get("action") == "remove":
        TeamMembership.objects.filter(team=team, user=member).delete()
        record_audit(request.user, "team.remove", "移出团队")
        messages.success(request, "已移出团队")
    else:
        TeamMembership.objects.get_or_create(team=team, user=member)
        record_audit(request.user, "team.add", "加入团队")
        messages.success(request, "已加入团队")
    return redirect("manage-teams")


@manage_only
def roles(request):
    return render(request, "manage/roles.html", _context(request))


@manage_only
@require_POST
@transaction.atomic
def role_change(request):
    if not _lock_firm_admin(request.user):
        return render(request, "manage/forbidden.html", status=403)
    member = User.objects.filter(pk=request.POST.get("user_id"), firm_id=request.user.firm_id).first()
    role_name = request.POST.get("role", "")
    if member is None or role_name not in ASSIGNABLE_ROLES:
        return render(request, "manage/roles.html", _context(request, error="只能调整本所的既定角色"), status=400)
    group, _created = Group.objects.get_or_create(name=role_name)
    if request.POST.get("action") == "remove":
        if role_name == ADMIN and _last_admin(member):
            return render(request, "manage/roles.html", _context(request, error="至少保留一名启用的管理员"), status=400)
        member.groups.remove(group)
        record_audit(request.user, "role.remove", "调整角色")
        messages.success(request, "已移除角色")
    else:
        member.groups.add(group)
        member.is_staff = False
        member.is_superuser = False
        member.save(update_fields=["is_staff", "is_superuser"])
        record_audit(request.user, "role.add", "调整角色")
        messages.success(request, "已授予角色")
    return redirect("manage-roles")


@manage_only
def devices(request):
    return render(request, "manage/devices.html", _context(request))


@manage_only
@require_POST
def device_register(request):
    member = User.objects.filter(pk=request.POST.get("user_id"), firm_id=request.user.firm_id).first()
    label = request.POST.get("label", "").strip()
    device_key = request.POST.get("device_key", "").strip()
    error = None
    if member is None:
        error = "只能登记本所成员的设备"
    elif not label:
        error = "请填写设备名称"
    elif not DEVICE_KEY_RE.fullmatch(device_key):
        error = "设备标识需要 8 到 80 位字母、数字、点或横线"
    elif Device.objects.filter(device_key=device_key).exists():
        error = "这台设备标识已经登记"
    if error:
        return render(request, "manage/devices.html", _context(request, error=error), status=400)
    Device.objects.create(firm_id=request.user.firm_id, user=member, label=label, device_key=device_key)
    record_audit(request.user, "device.register", "登记设备")
    messages.success(request, "已登记设备")
    return redirect("manage-devices")


@manage_only
@require_POST
def device_toggle(request, device_id: int):
    device = Device.objects.filter(pk=device_id, firm_id=request.user.firm_id).first()
    if device is None:
        return render(request, "manage/devices.html", _context(request, error="没有这台设备"), status=404)
    enable = request.POST.get("action") == "enable"
    device.enabled = enable
    device.disabled_at = None if enable else timezone.now()
    device.save(update_fields=["enabled", "disabled_at"])
    if not enable:
        revoke_device_sessions(device)
    record_audit(request.user, "device.enable" if enable else "device.disable", "启用设备" if enable else "停用设备")
    messages.success(request, "已启用设备" if enable else "已停用设备")
    return redirect("manage-devices")


@manage_only
def audit(request):
    return render(request, "manage/audit.html", _context(request))


@manage_only
def aliases(request):
    return render(request, "manage/aliases.html", _alias_context(request))


def _alias_context(request, **extra):
    payload = _context(request, aliases=PartyAlias.objects.filter(firm_id=request.user.firm_id).order_by("canonical_name", "id"))
    payload.update(extra)
    return payload


@manage_only
@require_POST
def alias_change(request):
    if request.POST.get("action") == "delete":
        alias = PartyAlias.objects.filter(pk=request.POST.get("alias_id"), firm_id=request.user.firm_id).first()
        if alias is None:
            return render(request, "manage/aliases.html", _alias_context(request, error="没有这条别名"), status=404)
        alias.delete()
        record_audit(request.user, "alias.remove", "删除主体别名")
        messages.success(request, "已删除主体别名")
        return redirect("manage-aliases")
    canonical = str(request.POST.get("canonical_name", "")).strip()
    alias_name = str(request.POST.get("alias", "")).strip()
    if not canonical or not alias_name or canonical == alias_name or len(canonical) > 200 or len(alias_name) > 200:
        return render(
            request,
            "manage/aliases.html",
            _alias_context(request, error="请填写主体和不同的别名"),
            status=400,
        )
    if PartyAlias.objects.filter(firm_id=request.user.firm_id, alias=alias_name).exists():
        return render(request, "manage/aliases.html", _alias_context(request, error="这个别名已经登记"), status=400)
    PartyAlias.objects.create(firm_id=request.user.firm_id, canonical_name=canonical, alias=alias_name)
    record_audit(request.user, "alias.add", "登记主体别名")
    messages.success(request, "已登记主体别名")
    return redirect("manage-aliases")


def _model_context(request, error="", *, inventory=None):
    from django.conf import settings

    from apps.practice.skills import ensure_model_setting, purpose_rows

    setting = ensure_model_setting(request.user.firm)
    return _context(
        request,
        error=error,
        purposes=purpose_rows(request.user),
        inventory=inventory,
        model_backend=settings.MODEL_BACKEND,
        allowed_model=setting.allowed_model,
        service_model=settings.OLLAMA_MODEL,
    )


@manage_only
def model_policy(request):
    from apps.practice import model_gateway

    if request.GET.get("local") == "1":
        try:
            choices = sorted(model_gateway.inventory(generation_only=True).items())
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            choices = []
        return render(request, "manage/model.html", _model_context(request, inventory=choices))
    return render(request, "manage/model.html", _model_context(request))


@manage_only
@require_POST
def model_purpose(request):
    from apps.practice.skills import set_purpose, set_retention, set_route

    action = request.POST.get("action", "")
    purpose = request.POST.get("purpose", "")
    if action in {"enable", "disable"}:
        updated = set_purpose(request.user, purpose, action == "enable")
        error = "只能调整既定用途"
    elif action in {"pin", "inherit"}:
        name = digest = ""
        if action == "pin":
            name, _, digest = request.POST.get("selection", "").partition("|")
        try:
            updated = (action == "inherit" or bool(name and digest)) and set_route(
                request.user, purpose, name, digest, request.POST.get("revision", ""),
            )
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            updated = False
        error = "未保存。请刷新并核对当前版本、本机生成模型和完整摘要。"
    elif action == "retain":
        updated = set_retention(request.user, purpose, request.POST.get("retention", ""))
        error = "只能选择既定的留存限制"
    else:
        updated = False
        error = "只能调整既定用途"
    if not updated:
        return render(request, "manage/model.html", _model_context(request, error=error), status=400)
    messages.success(request, "已更新模型配置")
    return redirect("manage-model")


@manage_only
@require_POST
def model_setting(request):
    from apps.practice.skills import set_allowed_model

    if not set_allowed_model(request.user, request.POST.get("allowed_model", "")):
        return render(request, "manage/model.html", _model_context(request, error="只能填写模型名称"), status=400)
    messages.success(request, "已更新允许的模型")
    return redirect("manage-model")
