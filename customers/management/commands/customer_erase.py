"""Erase one customer's personal details on request (B15.5). Needs a reason; audited without the values."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from customers import privacy
from customers.models import Customer


class Command(BaseCommand):
    help = "Erase one customer's personal details. Arguments: the reference and --reason."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("reference")
        parser.add_argument("--reason", required=True)

    def handle(self, *args: Any, **options: Any) -> None:
        ref = str(options["reference"]).upper()
        try:
            customer = Customer.objects.get(pk=int(ref.removeprefix("CUS-")))
        except (ValueError, Customer.DoesNotExist):
            raise CommandError(f"No customer {options['reference']}.") from None
        if not options["reason"].strip():
            raise CommandError("A reason is required.")
        done = privacy.erase_customer(customer.pk, reason=options["reason"].strip(), ref_source="request")
        self.stdout.write("erased" if done else "already erased")
