"""User approvals: nothing that commits the user happens without one."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from eventos.models.event import utcnow


class ApprovalAction(str, Enum):
    BOOK_VENDOR = "book_vendor"
    SEND_NEGOTIATION = "send_negotiation"
    APPLY_REPLACEMENT = "apply_replacement"
    SEND_INQUIRIES = "send_inquiries"  # design-vendor inquiry drafts from the mood board


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPLIED = "applied"  # approved and executed
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class Approval(BaseModel):
    approval_id: str  # short human-typeable id, e.g. "A3F9"
    event_id: str
    action: ApprovalAction
    summary: str
    details: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    decision_note: str | None = None
