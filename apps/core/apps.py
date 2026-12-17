from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    label = "core"

    def ready(self) -> None:
        from django.conf import settings

        settings.PRIVATE_MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
