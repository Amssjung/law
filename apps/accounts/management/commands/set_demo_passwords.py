import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.commands.seed_demo import DEMO_USERS
from apps.accounts.models import User


class Command(BaseCommand):
    help = "Set a local password on demo accounts that do not have one yet."

    def handle(self, *args, **options):
        if settings.APP_ENV not in {"development", "test"}:
            raise CommandError("set_demo_passwords only runs when APP_ENV is development or test")

        raw = os.environ.get("DEMO_USER_PASSWORD", "")
        if raw.strip() == "":
            raise CommandError(
                "DEMO_USER_PASSWORD is empty. Set it in the local .env and run this command again. "
                "Do not write the password into the repository or a log."
            )

        updated = 0
        skipped = 0
        for spec in DEMO_USERS:
            try:
                user = User.objects.get(username=spec["username"])
            except User.DoesNotExist as exc:
                raise CommandError("Run seed_demo before set_demo_passwords") from exc
            if user.has_usable_password():
                skipped += 1
                continue
            user.set_password(raw)
            user.save(update_fields=["password"])
            updated += 1

        self.stdout.write(f"passwords_set={updated} passwords_left_unchanged={skipped}")
