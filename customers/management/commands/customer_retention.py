"""Erase customers past the retention period (B15.5). Run it from the scheduler (monthly is enough)."""

from typing import Any

from django.core.management.base import BaseCommand

from customers import privacy


class Command(BaseCommand):
    help = "Erase the personal details of customers with no sale for the retention period."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--days", type=int, default=None, help="override CUSTOMER_RETENTION_DAYS")
        parser.add_argument(
            "--dry-run", action="store_true", help="list what would be erased, change nothing"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        days = options["days"]
        if days is not None and days < 30:
            self.stderr.write("Refusing a retention period under 30 days.")
            raise SystemExit(2)
        done = privacy.apply_retention(days, dry_run=options["dry_run"])
        verb = "would erase" if options["dry_run"] else "erased"
        self.stdout.write(f"{verb} {len(done)} customer(s): {', '.join(done)}")
