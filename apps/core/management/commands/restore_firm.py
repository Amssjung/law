from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.core.backup import BackupError, restore_backup


class Command(BaseCommand):
    help = "Restore a firm backup into the current isolated database."

    def add_arguments(self, parser):
        parser.add_argument("backup_dir")
        parser.add_argument("--allow-development", action="store_true")

    def handle(self, *args, **options):
        try:
            result = restore_backup(Path(options["backup_dir"]), allow_development=options["allow_development"])
        except BackupError as exc:
            raise CommandError(str(exc)) from exc
        if "previous_database" in result:
            self.stdout.write("保留的原库和原材料子目录：" + result["previous_database"])
        self.stdout.write("restore=ok")
