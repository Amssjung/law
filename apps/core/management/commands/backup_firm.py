from django.core.management.base import BaseCommand, CommandError

from apps.core.backup import BackupError, create_backup


class Command(BaseCommand):
    help = "Backup the current database and private files."

    def add_arguments(self, parser):
        parser.add_argument("--label", default="")

    def handle(self, *args, **options):
        try:
            target = create_backup(options["label"])
        except BackupError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"backup={target.name}")
