"""Normalized vendor quotation."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field

from eventos.models.event import new_id, utcnow
from eventos.models.vendor import PriceBasis, VendorCategory


class QuoteStatus(str, Enum):
    RECEIVED = "received"  # real quote from the vendor
    SIMULATED = "simulated"  # demo / simulated quote
    COUNTER_OFFER = "counter_offer"
    ACCEPTED_PENDING_CONFIRMATION = "accepted_pending_confirmation"
    SUPERSEDED = "superseded"
    VOID = "void"  # e.g. vendor cancelled


class Quotation(BaseModel):
    quote_id: str = Field(default_factory=lambda: new_id("quo"))
    event_id: str
    vendor_id: str
    vendor_name: str
    category: VendorCategory
    base_price: Decimal | None = None
    per_guest_price: Decimal | None = None
    guest_count_basis: int | None = None
    tax_rate: Decimal | None = None  # 0.0925 = 9.25%
    service_charge_rate: Decimal | None = None
    travel_charge: Decimal | None = None
    setup_charge: Decimal | None = None
    delivery_charge: Decimal | None = None
    overtime_rate_per_hour: Decimal | None = None
    expected_overtime_hours: Decimal | None = None
    other_fees: dict[str, Decimal] = Field(default_factory=dict)
    included_services: list[str] = Field(default_factory=list)
    service_duration_hours: Decimal | None = None
    deliverables: list[str] = Field(default_factory=list)
    deposit_amount: Decimal | None = None
    deposit_paid: Decimal = Decimal("0")
    cancellation_terms: str | None = None
    exclusions: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    status: QuoteStatus
    price_basis: PriceBasis
    source: str  # "demo_sample", "user_text", "simulated_counter_offer", ...
    supersedes_quote_id: str | None = None
    received_at: datetime = Field(default_factory=utcnow)
    notes: list[str] = Field(default_factory=list)


class QuoteBreakdown(BaseModel):
    quote_id: str
    base: Decimal
    service_charge: Decimal
    fees: dict[str, Decimal]
    tax: Decimal
    total: Decimal
    deposit: Decimal | None
    deposit_paid: Decimal
    balance_due: Decimal
    assumptions: list[str] = Field(default_factory=list)
