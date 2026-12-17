from django.core.management.base import BaseCommand

from apps.practice.worker import process_pending


class Command(BaseCommand):
    help = "Parse held case materials. Use --once for a single pass."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        if options["once"]:
            count = process_pending()
            self.stdout.write(f"jobs={count}")
            return
        import time

        while True:
            count = process_pending()
            if count == 0:
                time.sleep(1)
