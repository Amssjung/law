from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import include, path

from apps.accounts import manage_views
from apps.core import views
from apps.practice.legal_library import library

urlpatterns = [
    path("", views.service_home, name="service-home"),
    path("health/", views.health, name="health"),
    path("api/v1/version/", views.version_info, name="api-version"),
    path("api/v1/compatibility/", views.compatibility, name="api-compatibility"),
    path(
        "manage/login/",
        auth_views.LoginView.as_view(template_name="manage/login.html"),
        name="manage-login",
    ),
    path(
        "manage/logout/",
        auth_views.LogoutView.as_view(),
        name="manage-logout",
    ),
    path("manage/", views.manage_home, name="manage-home"),
    path("manage/members/", manage_views.members, name="manage-members"),
    path("manage/members/create/", manage_views.member_create, name="manage-member-create"),
    path("manage/members/<int:user_id>/", manage_views.member_toggle, name="manage-member-toggle"),
    path("manage/teams/", manage_views.teams, name="manage-teams"),
    path("manage/teams/create/", manage_views.team_create, name="manage-team-create"),
    path("manage/teams/members/", manage_views.team_member, name="manage-team-member"),
    path("manage/roles/", manage_views.roles, name="manage-roles"),
    path("manage/roles/change/", manage_views.role_change, name="manage-role-change"),
    path("manage/devices/", manage_views.devices, name="manage-devices"),
    path("manage/devices/register/", manage_views.device_register, name="manage-device-register"),
    path("manage/devices/<int:device_id>/", manage_views.device_toggle, name="manage-device-toggle"),
    path("manage/audit/", manage_views.audit, name="manage-audit"),
    path("manage/aliases/", manage_views.aliases, name="manage-aliases"),
    path("manage/aliases/change/", manage_views.alias_change, name="manage-alias-change"),
    path("manage/legal/", library, name="manage-legal"),
    path("manage/model/", manage_views.model_policy, name="manage-model"),
    path("manage/model/purpose/", manage_views.model_purpose, name="manage-model-purpose"),
    path("manage/model/setting/", manage_views.model_setting, name="manage-model-setting"),
    path("api/v1/", include("apps.practice.urls")),
]

if settings.DEBUG:
    from django.contrib.staticfiles.urls import staticfiles_urlpatterns

    urlpatterns += staticfiles_urlpatterns()
else:
    from django.urls import re_path
    from django.views.static import serve

    urlpatterns += [
        re_path(r"^static/(?P<path>.*)$", serve, {"document_root": settings.STATIC_ROOT}),
    ]
