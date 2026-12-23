from django.core.management.base import BaseCommand

from apps.practice.analysis import process_analysis
from apps.practice.worker import process_pending


class Command(BaseCommand):
    help = "Parse held materials and process one ready analysis step per pass."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        if options["once"]:
            count = process_pending()
            analyzed = process_analysis()
            self.stdout.write(f"jobs={count} analysis={analyzed}")
            return
        import time

        while True:
            count = process_pending() + process_analysis()
            if count == 0:
                time.sleep(1)
