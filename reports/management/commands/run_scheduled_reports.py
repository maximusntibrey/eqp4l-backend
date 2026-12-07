"""Generate the scheduled sales reports that are due (B15.3, O3.11).

Schedule it once a day shortly after midnight Africa/Accra (for example 00:30); it makes yesterday's daily
report, last week's after Sunday and last month's after the month ends, and catches up any missed run
inside the look-back window (7 days, 4 weeks, 3 months). Rerunning creates nothing twice.
"""

from datetime import datetime
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from reports.scheduling import run_due


class Command(BaseCommand):
    help = "Generate the daily, weekly and monthly sales reports that are due."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--now", help="ISO date-time to act as (testing and catch-up)")

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now()
        if options["now"]:
            try:
                now = datetime.fromisoformat(options["now"])
            except ValueError:
                raise CommandError("--now must be an ISO date-time.") from None
            if now.tzinfo is None:
                now = timezone.make_aware(now)
        counts = run_due(now)
        if counts["skipped"] == -1:
            self.stdout.write("another run is in progress; nothing done")
            return
        self.stdout.write(
            f"created {counts['created']}, skipped {counts['skipped']}, failed {counts['failed']}"
        )
        if counts["failed"]:
            raise SystemExit(1)
