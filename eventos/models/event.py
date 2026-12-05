"""Event brief, inspiration profile and related enums."""

from __future__ import annotations

import datetime as dt
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from pydantic import BaseModel, Field, field_validator


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EventType(str, Enum):
    WEDDING = "wedding"
    BIRTHDAY = "birthday"
    CORPORATE = "corporate"
    CONFERENCE = "conference"
    OTHER = "other"


class WorkflowStage(str, Enum):
    """Inspiration-first planning journey. Stages only move forward unless the user goes back."""

    INSPIRATION_DISCOVERY = "inspiration_discovery"
    MOOD_BOARD_BUILDING = "mood_board_building"
    MOOD_BOARD_REVIEW = "mood_board_review"
    STYLE_ANALYSIS = "style_analysis"  # profile shown, awaiting confirmation
    EVENT_REQUIREMENTS = "event_requirements"
    EVENT_BRIEF_CONFIRMATION = "event_brief_confirmation"
    AGENT_EXECUTION = "agent_execution"
    FINAL_PLAN = "final_plan"
    PLAN_MODIFICATION = "plan_modification"


class EventStatus(str, Enum):
    NEEDS_INFO = "needs_info"
    PLANNING = "planning"
    VENDORS_SHORTLISTED = "vendors_shortlisted"
    BOOKING_IN_PROGRESS = "booking_in_progress"
    CONTINGENCY = "contingency"


# Fields EventOS cannot plan without. Everything else is optional enrichment.
ESSENTIAL_FIELDS: tuple[str, ...] = ("event_type", "location", "date", "guest_count", "budget")

FIELD_QUESTIONS: dict[str, str] = {
    "event_type": "What kind of event is it (wedding, birthday, corporate, ...)?",
    "location": "Which city or area will the event be in?",
    "date": "What is the event date (e.g. 2027-06-12)?",
    "guest_count": "Roughly how many guests are you expecting?",
    "budget": "What is the total budget (e.g. $35,000)?",
}


class EventBrief(BaseModel):
    event_id: str = Field(default_factory=lambda: new_id("evt"))
    event_type: EventType | None = None
    event_name: str | None = None
    location: str | None = None
    date: dt.date | None = None
    guest_count: int | None = Field(default=None, gt=0, le=5000)
    budget: Decimal | None = Field(default=None, gt=0, le=Decimal("100000000"))
    currency: str = "USD"
    theme: str | None = None
    color_palette: list[str] = Field(default_factory=list)
    venue_preferences: list[str] = Field(default_factory=list)
    dietary_requirements: list[str] = Field(default_factory=list)
    accessibility_requirements: list[str] = Field(default_factory=list)
    other_constraints: list[str] = Field(default_factory=list)
    # Requirements collected after the mood board (all optional)
    zip_code: str | None = None
    venue_type: str | None = None  # e.g. "garden", "banquet hall", "hotel"
    indoor_outdoor: str | None = None  # "indoor" | "outdoor" | "either"
    venue_budget: Decimal | None = Field(default=None, gt=0)
    budget_covers: str | None = None  # what the total budget includes
    catering_preferences: str | None = None
    photo_video: str | None = None  # "photography" | "photography + videography" | "none"
    special_requests: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    status: EventStatus = EventStatus.NEEDS_INFO
    workflow_stage: WorkflowStage | None = None

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str) -> str:
        v = v.strip().upper()
        if len(v) != 3 or not v.isalpha():
            raise ValueError("currency must be a 3-letter ISO code")
        return v

    @field_validator(
        "color_palette",
        "venue_preferences",
        "dietary_requirements",
        "accessibility_requirements",
        "other_constraints",
    )
    @classmethod
    def _clean_list(cls, v: list[str]) -> list[str]:
        seen: list[str] = []
        for item in v:
            item = item.strip()
            if item and item.lower() not in {s.lower() for s in seen}:
                seen.append(item)
        return seen

    def missing_fields(self) -> list[str]:
        return [f for f in ESSENTIAL_FIELDS if getattr(self, f) in (None, "")]

    def is_complete(self) -> bool:
        return not self.missing_fields()

    def display_name(self) -> str:
        if self.event_name:
            return self.event_name
        parts = [self.theme, self.event_type.value if self.event_type else "event"]
        name = " ".join(p for p in parts if p).strip().title()
        return f"{name} in {self.location}" if self.location else name


class InspirationSource(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    SAMPLE = "sample"


class InspirationProfile(BaseModel):
    profile_id: str = Field(default_factory=lambda: new_id("insp"))
    event_id: str
    source: InspirationSource
    analysis_mode: str  # "llm", "vision_llm", "rule_based", "sample"
    raw_input: str = ""
    style_keywords: list[str] = Field(default_factory=list)
    colors: list[str] = Field(default_factory=list)
    decor_elements: list[str] = Field(default_factory=list)
    flowers: list[str] = Field(default_factory=list)
    venue_aesthetic: list[str] = Field(default_factory=list)
    mood: str | None = None
    # category -> keywords used by discovery / ranking
    vendor_hints: dict[str, list[str]] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
