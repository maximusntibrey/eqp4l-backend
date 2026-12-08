"""Remind about overdue in-transit assignments and transfers (B17.1).

Schedule it once or twice a day (Railway cron). Rerunning reminds nobody twice about the same dispatch.
"""

from typing import Any

from django.core.management.base import BaseCommand

from transfers.reminders import send_overdue_reminders


class Command(BaseCommand):
    help = "Send the overdue assignment and transfer reminders that are due."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"reminded {send_overdue_reminders()}")
