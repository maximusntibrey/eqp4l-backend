"""Delete store accounts whose phone number was never verified within the period (BST2.1, default 30 days),
and guest carts nobody has touched for 30 days (BST2.2).

Run daily on the scheduler (like `send_overdue_reminders`). `--dry-run` only counts them.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from shop_accounts.cart import purge_stale_guest_carts
from shop_accounts.services import purge_unverified


class Command(BaseCommand):
    help = "Delete unverified store customer accounts older than the purge period (default 30 days)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, default=None, help="Override the period in days.")
        parser.add_argument("--dry-run", action="store_true", help="Count only; delete nothing.")

    def handle(self, *args: Any, **options: Any) -> None:
        days = options["days"]
        if days is not None and days < 1:
            self.stderr.write("--days must be at least 1.")
            raise SystemExit(2)
        count = purge_unverified(days, dry_run=options["dry_run"])
        verb = "would delete" if options["dry_run"] else "deleted"
        self.stdout.write(f"{verb} {count} unverified account(s).")
        carts = purge_stale_guest_carts(dry_run=options["dry_run"])
        self.stdout.write(f"{verb} {carts} stale guest cart(s).")
