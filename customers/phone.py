"""Phone number identity (B13.16): one canonical form per person, so the same number is never two customers.

Ghana numbers are written many ways (024 123 4567, +233 24 123 4567, 233241234567, 00233 24 123 4567): all
become `+233241234567`. A Ghana number has 9 digits after the country code and starts 2, 3 or 5 (mobile and
landline ranges). A number of another country must be written with its country code (`+` or `00`) and is kept
as `+` and 8 to 15 digits. Anything else is refused with a plain message naming the format to use.
"""

import re

GHANA = "233"
CANONICAL = re.compile(r"^\+[1-9][0-9]{7,14}$")
HELP = "Enter a phone number such as 024 123 4567 or +233 24 123 4567."


class InvalidPhone(ValueError):
    """The text is not a phone number we can use."""


def normalise_phone(raw: str) -> str:
    text = re.sub(r"[\s\-().]", "", raw or "")
    if not re.fullmatch(r"\+?[0-9]+", text):
        raise InvalidPhone(HELP)
    international = text.startswith("+") or text.startswith("00")
    digits = text.lstrip("+")
    if digits.startswith("00"):
        digits = digits[2:]
    if international and not digits.startswith(GHANA):
        if not 8 <= len(digits) <= 15 or digits[0] == "0":
            raise InvalidPhone(HELP)
        return f"+{digits}"
    if international or (digits.startswith(GHANA) and len(digits) == 12):
        national = digits[len(GHANA) :]
    elif digits.startswith("0"):
        national = digits[1:]
    else:
        raise InvalidPhone(HELP)
    if len(national) != 9 or national[0] not in "235":
        raise InvalidPhone(HELP)
    return f"+{GHANA}{national}"
