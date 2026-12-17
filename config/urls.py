from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import path

from apps.core import views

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
]

if settings.DEBUG:
    from django.contrib.staticfiles.urls import staticfiles_urlpatterns

    urlpatterns += staticfiles_urlpatterns()
