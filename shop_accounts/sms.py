"""The SMS adapter (BST2.1): how a sign-in code reaches a customer's phone.

`SmsAdapter` is the interface the rest of the code uses. `FakeSmsAdapter` (the default) sends nothing: it
keeps
the messages in `outbox`, which the tests read. `HubtelSmsAdapter` is the real one and needs the owner's
Hubtel
account and sender name (a gate, STOREFRONT_PLAN 14.2 and 16.6): until then choosing it fails loudly
instead of
pretending to send. No provider key is read or stored anywhere in this code.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from django.conf import settings


class SmsError(RuntimeError):
    """The message could not be handed to the provider."""


@dataclass(frozen=True)
class SmsMessage:
    to: str
    text: str


class SmsAdapter(ABC):
    @abstractmethod
    def send(self, to: str, text: str) -> None:
        """Send `text` to the canonical phone number `to`. Raise `SmsError` when it cannot be sent."""


class FakeSmsAdapter(SmsAdapter):
    """Local and test use: nothing leaves the machine. Messages pile up in `outbox`."""

    outbox: list[SmsMessage] = []  # noqa: RUF012  (shared on purpose: tests read what any instance sent)

    def send(self, to: str, text: str) -> None:
        self.outbox.append(SmsMessage(to, text))


class HubtelSmsAdapter(SmsAdapter):
    """Not wired: needs the owner's Hubtel keys and sender name, and the request format checked against
    Hubtel's own documentation (OQ-BST2-2). Selecting it today is a configuration error."""

    def send(self, to: str, text: str) -> None:
        raise SmsError("The Hubtel SMS adapter is not configured. Set SHOP_SMS_BACKEND=fake until it is.")


BACKENDS: dict[str, type[SmsAdapter]] = {"fake": FakeSmsAdapter, "hubtel": HubtelSmsAdapter}


def get_adapter() -> SmsAdapter:
    name = str(settings.SHOP_SMS_BACKEND)
    try:
        return BACKENDS[name]()
    except KeyError:
        raise SmsError(f"Unknown SHOP_SMS_BACKEND '{name}'.") from None
