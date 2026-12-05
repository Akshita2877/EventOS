"""Vendor model with explicit data-provenance fields."""

from __future__ import annotations

from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field

from eventos.models.event import new_id


class VendorCategory(str, Enum):
    VENUE = "venue"
    CATERING = "catering"
    PHOTOGRAPHY = "photography"
    DECOR = "decor"  # florists & floral decor
    # Design-execution categories (Inspiration Studio vendor hand-off)
    VIDEOGRAPHY = "videography"
    DECORATOR = "decorator"  # wedding decorators / event design companies
    PLANNER = "planner"
    LIGHTING = "lighting"
    RENTALS = "rentals"


class DataSource(str, Enum):
    GOOGLE_PLACES = "google_places"  # live API result
    DEMO = "demo"  # fictional, simulated demonstration data
    USER = "user"  # entered by the user


class PriceBasis(str, Enum):
    PUBLISHED = "published"  # vendor's publicly published price
    ESTIMATED = "estimated"  # EventOS estimate (category benchmark), NOT a vendor price
    VENDOR_QUOTED = "vendor_quoted"  # a quotation the vendor actually provided
    SIMULATED = "simulated"  # demo data
    UNKNOWN = "unknown"


class Availability(str, Enum):
    UNVERIFIED = "unverified"
    SIMULATED_AVAILABLE = "simulated_available"  # demo data says available; not real
    VENDOR_CONFIRMED = "vendor_confirmed"
    UNAVAILABLE = "unavailable"


class Verification(str, Enum):
    UNVERIFIED = "unverified"
    LISTING_VERIFIED = "listing_verified"  # business exists per live listing API
    DEMO_FICTIONAL = "demo_fictional"


class VendorPolicies(BaseModel):
    """Operational policies. ``None`` always means *unknown*, never *false*."""

    # Venue-side
    max_capacity: int | None = None
    allows_external_catering: bool | None = None
    in_house_caterer_id: str | None = None  # external_id of the venue's in-house caterer
    has_kitchen: bool | None = None
    setup_access_hours_before: float | None = None
    delivery_window: str | None = None  # "HH:MM-HH:MM"
    curfew: str | None = None  # "HH:MM" latest end time
    external_vendor_fee: Decimal | None = None
    requires_vendor_insurance: bool | None = None
    outdoor_space: bool | None = None
    wheelchair_accessible: bool | None = None
    allows_hanging_installations: bool | None = None
    allows_open_flame: bool | None = None
    # Vendor-side
    max_guests: int | None = None
    requires_kitchen: bool | None = None
    setup_hours_needed: float | None = None
    vendor_delivery_window: str | None = None
    coverage_hours: float | None = None
    overtime_rate_per_hour: Decimal | None = None
    has_insurance: bool | None = None
    dietary_options: list[str] | None = None
    travel_radius_miles: float | None = None


class Vendor(BaseModel):
    vendor_id: str = Field(default_factory=lambda: new_id("ven"))
    event_id: str
    name: str
    category: VendorCategory
    address: str | None = None
    location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    rating_count: int | None = None
    website: str | None = None
    phone: str | None = None
    email: str | None = None
    source: DataSource
    external_id: str  # place id or demo id; used for idempotent upserts
    source_url: str | None = None
    price_estimate: Decimal | None = None
    price_basis: PriceBasis = PriceBasis.UNKNOWN
    price_note: str | None = None
    price_level: str | None = None
    availability: Availability = Availability.UNVERIFIED
    verification: Verification = Verification.UNVERIFIED
    policies: VendorPolicies = Field(default_factory=VendorPolicies)
    tags: list[str] = Field(default_factory=list)
    relevance_score: float = 0.0
    ranking_reasons: list[str] = Field(default_factory=list)
    description: str | None = None  # provider description (e.g. Google editorial summary)
    style_score: float = 0.0  # mood-board match from evidence (0 when no evidence)
    style_evidence: list[str] = Field(default_factory=list)  # where each style claim comes from
    also_offers: list[str] = Field(default_factory=list)  # other design categories it appeared in
    image_url: str | None = None  # Google Places photo (live vendors only; never for demo data)
    image_attribution: str | None = None
    shortlisted: bool = True
    excluded_reason: str | None = None

    @property
    def is_simulated(self) -> bool:
        return self.source == DataSource.DEMO

    def provenance_label(self) -> str:
        if self.source == DataSource.GOOGLE_PLACES:
            return "LIVE (Google Places)"
        if self.source == DataSource.DEMO:
            return "DEMO DATA (fictional)"
        return "USER-PROVIDED"
