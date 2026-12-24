"""法源包维护不读取案件。批准时绑定审核人看到的内容及当前启用版。"""
from collections import Counter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.accounts.audit import record_audit
from apps.accounts.models import LawFirm, User
from apps.accounts.roles import ADMIN, REVIEWER
from apps.practice.legal_sources import MAX_BYTES, identity, intact, parse_pack
from apps.practice.models import LegalEdition


def roles(user):
    return set(User.objects.filter(pk=user.pk, is_active=True, firm_id=user.firm_id)
               .values_list("groups__name", flat=True))


def comparison(edition, current):
    """按条目身份对照整库。换版本或改条号按新增和移除分别列出，不推定继承关系。"""
    prior = {identity(row): row for row in current.entries} if current else {}
    items = []
    for row in edition.entries:
        before = prior.pop(identity(row), None)
        if not before:
            change = "新增"
        elif row == before:
            change = "保留"
        elif all(row.get(k) == before.get(k) for k in (row.keys() | before.keys()) - {"verified_on"}):
            change = "仅更新核验日"
        else:
            change = "修改"
        items.append(dict(row=row, change=change, before=before if change == "修改" else None))
    items.extend(dict(row=row, change="移除") for row in prior.values())
    counts = Counter(item["change"] for item in items)
    backwards = bool(current and edition.through < current.through)
    return dict(items=items, counts=dict(counts), backwards=backwards,
                risk=bool(backwards or counts["修改"] or counts["移除"]))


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
            return "请选择不超过 800 万字节的 UTF-8 JSON 文件"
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
            if not User.objects.filter(pk=edition.submitted_by_id, firm_id=user.firm_id,
                                       is_active=True, groups__name=ADMIN).exists():
                return "提交人已无本所维护权限，请撤回并重新提交"
            old = editions.select_for_update().filter(status=LegalEdition.ACTIVE).first()
            if request.POST.get("replaces") != str(old.pk if old else 0):
                return "启用版本已变化，请重新核对替换范围"
            if old:
                if not intact(old) or old.digest != request.POST.get("replaces_digest"):
                    return "原启用版内容已变化或损坏，请重新核对"
                if comparison(edition, old)["risk"] and request.POST.get("changes_verified") != "yes":
                    return "请另行确认修改、移除的历史条目或截止日回退"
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
    editions = LegalEdition.objects.filter(firm_id=request.user.firm_id).order_by("-pk")
    history = list(editions.values("pk", "label", "status"))
    selected = request.GET.get("edition")
    if selected is None and history:
        selected = str(history[0]["pk"])
    context = dict(admin=ADMIN in grants, reviewer=REVIEWER in grants, error=error, history=history)
    if history:
        if selected not in {str(row["pk"]) for row in history}:
            return render(request, "manage/forbidden.html", status=404)
        edition = editions.select_related("submitted_by", "approved_by").get(pk=int(selected))
        current = editions.filter(status=LegalEdition.ACTIVE).first()
        pending = edition.status == LegalEdition.PENDING
        damaged = not intact(edition) or (pending and current and not intact(current))
        diff = comparison(edition, current) if pending and not damaged else None
        items = diff["items"] if diff else ([] if damaged else [dict(row=row) for row in edition.entries])
        kinds = sorted({item["row"]["kind"] for item in items})
        kind, change_type = request.GET.get("kind", ""), request.GET.get("change", "")
        filtered = [item for item in items if (not kind or item["row"]["kind"] == kind)
                    and (not change_type or item.get("change") == change_type)]
        context.update(edition=edition, current=current, diff=diff, kinds=kinds, kind=kind,
                       change_type=change_type, page=Paginator(filtered, 25).get_page(request.GET.get("page")),
                       damaged=damaged)
    return render(request, "manage/legal.html", context, status=400 if error else 200)
