"""Export everything held about one customer as JSON (a data-subject access request, B15.5)."""

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from customers import privacy
from customers.models import Customer


class Command(BaseCommand):
    help = "Print one customer's data as JSON. Argument: the reference, for example CUS-000012."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("reference")

    def handle(self, *args: Any, **options: Any) -> None:
        ref = str(options["reference"]).upper()
        try:
            customer = Customer.objects.get(pk=int(ref.removeprefix("CUS-")))
        except (ValueError, Customer.DoesNotExist):
            raise CommandError(f"No customer {options['reference']}.") from None
        self.stdout.write(json.dumps(privacy.export_customer(customer), indent=2))
