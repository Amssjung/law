from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.core.backup import latest_backup_status

from config.version import (
    API_VERSION,
    MIN_CLIENT_VERSION,
    SERVICE_VERSION,
    version_at_least,
)

MANAGE_GROUP = "律所管理员"


def _no_store(response):
    response["Cache-Control"] = "no-store"
    return response


def service_home(request):
    return _no_store(
        render(
            request,
            "service_home.html",
            {"service_version": SERVICE_VERSION, "app_env": settings.APP_ENV},
        )
    )


def health(request):
    database = "ok"
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        database = "unavailable"
    status = 200 if database == "ok" else 503
    payload = {
        "status": "ok" if database == "ok" else "unavailable",
        "database": database,
        "service_version": SERVICE_VERSION,
        "app_env": settings.APP_ENV,
    }
    return _no_store(JsonResponse(payload, status=status))


@api_view(["GET"])
@permission_classes([AllowAny])
def version_info(request):
    response = Response(
        {
            "api_version": API_VERSION,
            "service_version": SERVICE_VERSION,
            "min_client_version": MIN_CLIENT_VERSION,
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@api_view(["GET"])
@permission_classes([AllowAny])
def compatibility(request):
    client_version = request.query_params.get("client_version", "")
    compatible = version_at_least(client_version, MIN_CLIENT_VERSION)
    response = Response(
        {
            "client_version": client_version,
            "min_client_version": MIN_CLIENT_VERSION,
            "service_version": SERVICE_VERSION,
            "compatible": compatible,
            "write_allowed": compatible,
        }
    )
    response["Cache-Control"] = "no-store"
    return response


@login_required
def manage_home(request):
    allowed = request.user.groups.filter(name=MANAGE_GROUP).exists()
    template = "manage/home.html" if allowed else "manage/forbidden.html"
    status = 200 if allowed else 403
    database = "ok"
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        database = "unavailable"
    backup = latest_backup_status()
    return _no_store(
        render(
            request,
            template,
            {
                "service_version": SERVICE_VERSION,
                "app_env": settings.APP_ENV,
                "model_backend": settings.MODEL_BACKEND,
                "database": database,
                "backup": backup,
            },
            status=status,
        )
    )
