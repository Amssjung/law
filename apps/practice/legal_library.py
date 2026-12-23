"""法源包维护不读取案件。批准时绑定审核人看到的内容及当前启用版。"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.audit import record_audit
from apps.accounts.models import LawFirm, User
from apps.accounts.roles import ADMIN, REVIEWER
from apps.practice.legal_sources import MAX_BYTES, intact, parse_pack
from apps.practice.models import LegalEdition


def roles(user):
    return set(User.objects.filter(pk=user.pk, is_active=True, firm_id=user.firm_id)
               .values_list("groups__name", flat=True))


@transaction.atomic
def change(request):
    user = request.user
    LawFirm.objects.select_for_update().get(pk=user.firm_id)
    grants = roles(user)
    editions = LegalEdition.objects.filter(firm_id=user.firm_id)
    action = request.POST.get("action")
    if action == "submit" and ADMIN in grants:
        file = request.FILES.get("pack")
        if not file or file.size > MAX_BYTES:
            return "请选择不超过 100 万字节的 UTF-8 JSON 文件"
        try:
            pack = parse_pack(file.read())
        except (ValueError, RecursionError, OverflowError):
            return "法源包格式、内容、版本或核验日期无效，请核对导入规范"
        if editions.filter(label=pack["label"]).exists():
            return "批次名称已使用，请另建批次"
        edition = editions.create(**pack, firm_id=user.firm_id, submitted_by=user)
        message = "法源包已提交复核"
    else:
        key = request.POST.get("edition", "")
        if not key.isascii() or not key.isdigit() or len(key) > 18:
            return "法源包不存在"
        edition = editions.select_for_update().filter(pk=int(key)).first()
        if not edition or edition.digest != request.POST.get("digest") or edition.status != request.POST.get("status"):
            return "法源包不存在或状态已变化，请刷新"
        if action == "approve" and REVIEWER in grants and edition.status == LegalEdition.PENDING:
            if edition.submitted_by_id == user.pk or request.POST.get("verified") != "yes" or not intact(edition):
                return "须由另一位指定审核人核对原文、日期和适用条件后批准"
            old = editions.filter(status=LegalEdition.ACTIVE).first()
            if request.POST.get("replaces") != str(old.pk if old else 0):
                return "启用版本已变化，请重新核对替换范围"
            if old:
                old.status, old.retired_at = LegalEdition.RETIRED, timezone.now()
                old.save(update_fields=["status", "retired_at"])
                record_audit(user, "legal.replace", "法源库换版停用", target_type="legal_edition", target_id=old.pk)
            edition.status = LegalEdition.ACTIVE
            edition.approved_by, edition.approved_at = user, timezone.now()
            message = "已启用整批法源"
        elif action == "retire" and grants & {ADMIN, REVIEWER} and edition.status != LegalEdition.RETIRED:
            edition.status, edition.retired_at = LegalEdition.RETIRED, timezone.now()
            message = "已撤回法源包"
        else:
            return "当前角色或状态不允许此操作"
        edition.save()
    record_audit(user, "legal." + action, message, target_type="legal_edition", target_id=edition.pk)
    messages.success(request, message)
    return None


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def library(request):
    grants = roles(request.user)
    if not request.user.firm_id or not grants & {ADMIN, REVIEWER}:
        return render(request, "manage/forbidden.html", status=403)
    error = None
    if request.method == "POST":
        error = change(request)
        if not error:
            return redirect("manage-legal")
    editions = LegalEdition.objects.filter(firm_id=request.user.firm_id).select_related(
        "submitted_by", "approved_by",
    ).order_by("-pk")
    return render(request, "manage/legal.html", dict(
        admin=ADMIN in grants, reviewer=REVIEWER in grants, error=error,
        current=editions.filter(status=LegalEdition.ACTIVE).first(), editions=editions,
    ), status=400 if error else 200)
