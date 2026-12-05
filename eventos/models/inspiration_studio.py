"""Inspiration Studio: iterative visual discovery and the persistent mood board."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from eventos.models.event import new_id, utcnow


class DiscoveryMode(str, Enum):
    SEARCH = "search"  # initial natural-language search
    EXPLORE = "explore"  # "I have no idea": one image from each of several distinct aesthetics
    CONTINUE = "continue"  # next batch for the same query
    MORE_LIKE_THIS = "more_like_this"
    DIFFERENT_DIRECTION = "different_direction"


class StudioImage(BaseModel):
    """One image from an image provider. URLs are for temporary display only (see provider terms)."""

    image_id: str  # stable provider id
    provider: str  # "pixabay" | "openverse"
    preview_url: str  # display URL (Pixabay webformatURL: valid ~24h, refreshed by id)
    source_url: str  # provider page for attribution
    tags: list[str] = Field(default_factory=list)
    caption: str | None = None  # provider title, when it has one (Openverse)
    label: str | None = None  # aesthetic it represents (explore rounds)
    photographer: str | None = None
    photographer_url: str | None = None
    license: str | None = None  # e.g. "Pixabay Content License", "CC BY 2.0"
    license_url: str | None = None
    fetched_at: datetime = Field(default_factory=utcnow)

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.image_id}"

    def title(self) -> str:
        if self.label:
            return self.label
        if self.caption:
            return self.caption[:60]
        return ", ".join(t for t in self.tags[:3]).title() or "Inspiration image"


class SavedImage(StudioImage):
    discovery_query: str = ""
    round_no: int | None = None
    selected_at: datetime = Field(default_factory=utcnow)


class VisualAttributes(BaseModel):
    """What the vision model saw in one reference image."""

    colors: list[str] = Field(default_factory=list)
    flowers: list[str] = Field(default_factory=list)
    decor_style: list[str] = Field(default_factory=list)
    lighting: str | None = None
    table_settings: list[str] = Field(default_factory=list)
    venue: list[str] = Field(default_factory=list)
    architecture: list[str] = Field(default_factory=list)
    aesthetic: list[str] = Field(default_factory=list)
    mood: str | None = None
    source: str = "vision"  # "vision" | "tags" (metadata only, when vision is unavailable)


class DiscoveryRound(BaseModel):
    round_id: str = Field(default_factory=lambda: new_id("rnd"))
    event_id: str
    round_no: int
    mode: DiscoveryMode
    query: str
    provider: str
    reference_image: StudioImage | None = None
    reference_attributes: VisualAttributes | None = None
    variation: str | None = None  # what "Different direction" changed
    results: list[StudioImage] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)


class StudioStyleProfile(BaseModel):
    """Collection-level analysis of the finished mood board."""

    theme: str | None = None
    overall_aesthetic: str | None = None
    color_palette: list[str] = Field(default_factory=list)
    flowers: list[str] = Field(default_factory=list)
    decor_elements: list[str] = Field(default_factory=list)
    lighting: str | None = None
    table_settings: list[str] = Field(default_factory=list)
    stage_and_entrance: list[str] = Field(default_factory=list)
    architecture: list[str] = Field(default_factory=list)
    venue_preferences: list[str] = Field(default_factory=list)
    common_patterns: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    confidence: float | None = None
    analysis_mode: str = "vision"  # "vision" | "metadata_only"
    analyzed_image_keys: list[str] = Field(default_factory=list)  # images the model actually saw
    skipped_image_keys: list[str] = Field(default_factory=list)
    board_signature: str = ""  # which selection this profile describes (idempotent finish)
    confirmed: bool = False  # user approved this interpretation (gate for vendor execution)
    corrections: list[str] = Field(default_factory=list)  # user refinements applied
    created_at: datetime = Field(default_factory=utcnow)


class MoodBoard(BaseModel):
    event_id: str
    selected_images: list[SavedImage] = Field(default_factory=list)
    current_reference_key: str | None = None
    current_round_no: int | None = None
    exploration_history: list[dict[str, Any]] = Field(default_factory=list)  # round summaries
    style_profile: StudioStyleProfile | None = None
    execution: dict[str, Any] | None = None  # latest design-execution summary (vendors, estimate, inquiries)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def has(self, key: str) -> bool:
        return any(i.key == key for i in self.selected_images)

    def signature(self) -> str:
        return "|".join(sorted(i.key for i in self.selected_images))
