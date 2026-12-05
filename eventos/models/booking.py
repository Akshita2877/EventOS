"""Bookings, negotiations, cancellations, compatibility results and execution records."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from eventos.models.event import new_id, utcnow


class BookingStatus(str, Enum):
    # A booking is never "confirmed" without vendor evidence.
    PENDING_VENDOR_CONFIRMATION = "pending_vendor_confirmation"
    VENDOR_CONFIRMED = "vendor_confirmed"
    CANCELLED_BY_VENDOR = "cancelled_by_vendor"
    CANCELLED_BY_USER = "cancelled_by_user"


class Booking(BaseModel):
    booking_id: str = Field(default_factory=lambda: new_id("bkg"))
    event_id: str
    vendor_id: str
    vendor_name: str
    category: str
    quote_id: str | None = None
    status: BookingStatus = BookingStatus.PENDING_VENDOR_CONFIRMATION
    approved_via: str | None = None  # approval id
    confirmation_evidence: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    notes: list[str] = Field(default_factory=list)


class CompatibilityStatus(str, Enum):
    COMPATIBLE = "COMPATIBLE"
    CONFLICT = "CONFLICT"
    NEEDS_VERIFICATION = "NEEDS_VERIFICATION"


class CompatibilityResult(BaseModel):
    eval_id: str = Field(default_factory=lambda: new_id("cmp"))
    event_id: str
    rule: str
    vendor_ids: list[str]
    vendor_names: list[str]
    status: CompatibilityStatus
    explanation: str
    evidence: str
    follow_up: str | None = None
    extra_cost: Decimal = Decimal("0")
    cost_vendor_id: str | None = None  # vendor whose bill the extra cost lands on
    cost_label: str | None = None  # e.g. "external vendor fee", "overtime"
    created_at: datetime = Field(default_factory=utcnow)


class NegotiationStatus(str, Enum):
    DRAFT = "draft"
    SIMULATED_SENT = "simulated_sent"  # never actually delivered
    SENT = "sent"  # provider confirmed delivery
    COUNTER_RECEIVED = "counter_received"
    CLOSED = "closed"


class Negotiation(BaseModel):
    negotiation_id: str = Field(default_factory=lambda: new_id("neg"))
    event_id: str
    vendor_id: str
    vendor_name: str
    kind: str  # "inquiry" | "proposal"
    message: str
    target_price: Decimal | None = None
    original_quote_id: str | None = None
    counter_quote_id: str | None = None
    status: NegotiationStatus = NegotiationStatus.DRAFT
    delivery_note: str | None = None
    simulated_reply: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class CancellationStatus(str, Enum):
    OPEN = "open"
    PLAN_PROPOSED = "plan_proposed"
    RESOLVED = "resolved"


class CancellationEvent(BaseModel):
    cancellation_id: str = Field(default_factory=lambda: new_id("cxl"))
    event_id: str
    vendor_id: str
    vendor_name: str
    category: str
    booking_id: str | None = None
    reason: str
    simulated: bool
    days_before_event: int | None = None
    status: CancellationStatus = CancellationStatus.OPEN
    replacement_vendor_id: str | None = None
    detected_at: datetime = Field(default_factory=utcnow)


class RunStatus(str, Enum):
    SUCCESS = "success"
    DEGRADED = "degraded"  # completed using a fallback; reason recorded
    FAILED = "failed"


class AgentRun(BaseModel):
    run_id: str = Field(default_factory=lambda: new_id("run"))
    event_id: str | None
    module: str
    action: str
    status: RunStatus
    attempts: int = 1
    duration_ms: int = 0
    error: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime = Field(default_factory=utcnow)
