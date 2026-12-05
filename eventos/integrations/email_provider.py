"""Email provider abstraction.

Only a simulated provider ships today. It NEVER claims delivery: ``delivered`` is always
False and ``simulated`` is always True. A real provider must set ``delivered=True`` only
after the provider API confirms acceptance of the message.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class EmailResult:
    provider: str
    delivered: bool
    simulated: bool
    detail: str
    provider_message_id: str | None = None


class EmailProvider(ABC):
    name = "base"

    @abstractmethod
    def send(self, to: str | None, subject: str, body: str) -> EmailResult: ...


class SimulatedEmailProvider(EmailProvider):
    name = "simulated"

    def __init__(self) -> None:
        self.outbox: list[dict[str, str | None]] = []

    def send(self, to: str | None, subject: str, body: str) -> EmailResult:
        self.outbox.append({"to": to, "subject": subject, "body": body})
        return EmailResult(
            provider=self.name,
            delivered=False,
            simulated=True,
            detail="SIMULATED: no email provider is configured, so nothing was sent.",
        )
