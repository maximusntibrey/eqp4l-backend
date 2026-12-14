"""Gap-free document numbers for the services module (plan section 3): SJ, SR, SI, VP, and SQ per job.

The counter row is locked with `select_for_update` while a number is issued, so numbers are sequential
with no gaps and no duplicates under concurrency. Call inside a transaction: a rolled-back action gives
its number back.
"""

from services.models import Series, ServiceCounter

PREFIX = {
    Series.JOB: "SJ",
    Series.RECEIPT: "SR",
    Series.INVOICE: "SI",
    Series.VENDOR_PAYMENT: "VP",
}


def format_number(series: str, number: int) -> str:
    return f"{PREFIX[Series(series)]}-{number:04d}"


def next_number(series: str) -> tuple[int, str]:
    """The next number of a series as (sequence, formatted), e.g. (7, "SJ-0007")."""
    ServiceCounter.objects.get_or_create(series=series)
    counter = ServiceCounter.objects.select_for_update().get(series=series)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return counter.last_number, format_number(series, counter.last_number)


def quote_number(job_number: int, revision: int) -> str:
    return f"SQ-{job_number:04d}-{revision}"
