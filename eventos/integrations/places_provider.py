"""Business-discovery providers.

* ``GooglePlacesProvider`` - live results from the Google Places API (New) Text Search.
* ``DemoVendorProvider``   - fictional, clearly labeled demo vendors from demo/sample_vendors.json.

Providers return raw ``VendorCandidate`` objects; ranking/filtering lives in the discovery agent.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from eventos.config import DEMO_DIR

log = logging.getLogger("eventos.places")

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.rating",
        "places.userRatingCount",
        "places.websiteUri",
        "places.nationalPhoneNumber",
        "places.priceLevel",
        "places.googleMapsUri",
        "places.businessStatus",
        "places.types",
    ]
)

CATEGORY_QUERIES: dict[str, str] = {
    "venue": "wedding venue",
    "catering": "wedding catering",
    "photography": "wedding photographer",
    "decor": "wedding florist decor",
}


class ProviderError(RuntimeError):
    pass


@dataclass
class VendorCandidate:
    source: str  # "google_places" | "demo"
    external_id: str
    name: str
    category: str
    address: str | None = None
    location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    rating: float | None = None
    rating_count: int | None = None
    website: str | None = None
    phone: str | None = None
    email: str | None = None
    source_url: str | None = None
    price_level: str | None = None
    business_status: str | None = None
    published_price: float | None = None
    simulated_price: float | None = None
    simulated_price_per_guest: float | None = None
    simulated_available: bool | None = None
    policies: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)


class DiscoveryProvider(ABC):
    name = "base"

    @abstractmethod
    async def search(
        self, category: str, location: str, keywords: list[str], limit: int = 6
    ) -> list[VendorCandidate]: ...


class GooglePlacesProvider(DiscoveryProvider):
    name = "google_places"

    def __init__(self, api_key: str, timeout_s: float = 12.0, transport: httpx.AsyncBaseTransport | None = None):
        self._api_key = api_key
        self._timeout = timeout_s
        self._transport = transport

    async def search(
        self, category: str, location: str, keywords: list[str], limit: int = 6
    ) -> list[VendorCandidate]:
        base = CATEGORY_QUERIES.get(category, category)
        extra = " ".join(keywords[:2])
        query = f"{extra} {base} in {location}".strip()
        body = {"textQuery": query, "maxResultCount": max(1, min(limit, 20))}
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self._api_key,
            "X-Goog-FieldMask": PLACES_FIELD_MASK,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                resp = await client.post(PLACES_SEARCH_URL, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Google Places request failed: {type(exc).__name__}: {exc}") from exc
        if resp.status_code != 200:
            detail = resp.text[:300]
            raise ProviderError(f"Google Places HTTP {resp.status_code}: {detail}")
        places = resp.json().get("places", []) or []
        out: list[VendorCandidate] = []
        for p in places:
            loc = p.get("location") or {}
            out.append(
                VendorCandidate(
                    source=self.name,
                    external_id=p.get("id", ""),
                    name=(p.get("displayName") or {}).get("text", "Unknown"),
                    category=category,
                    address=p.get("formattedAddress"),
                    location=location,
                    latitude=loc.get("latitude"),
                    longitude=loc.get("longitude"),
                    rating=p.get("rating"),
                    rating_count=p.get("userRatingCount"),
                    website=p.get("websiteUri"),
                    phone=p.get("nationalPhoneNumber"),
                    source_url=p.get("googleMapsUri"),
                    price_level=p.get("priceLevel"),
                    business_status=p.get("businessStatus"),
                    tags=list(p.get("types") or []),
                )
            )
        return [c for c in out if c.external_id]


class DemoVendorProvider(DiscoveryProvider):
    """Fictional vendors for reproducible demos. Never presented as real businesses."""

    name = "demo"

    def __init__(self, path: Path | None = None):
        self._path = path or DEMO_DIR / "sample_vendors.json"
        self._data: list[dict[str, Any]] | None = None

    def _load(self) -> list[dict[str, Any]]:
        if self._data is None:
            with open(self._path, encoding="utf-8") as f:
                self._data = json.load(f)["vendors"]
        return self._data

    async def search(
        self, category: str, location: str, keywords: list[str], limit: int = 6
    ) -> list[VendorCandidate]:
        out = []
        for v in self._load():
            if v["category"] != category:
                continue
            out.append(
                VendorCandidate(
                    source=self.name,
                    external_id=v["id"],
                    name=v["name"],
                    category=category,
                    address=v.get("address"),
                    location=v.get("city"),
                    rating=v.get("rating"),
                    rating_count=v.get("rating_count"),
                    website=None,  # fictional: no real URLs
                    email=v.get("email"),
                    simulated_price=v.get("price_estimate"),
                    simulated_price_per_guest=v.get("price_per_guest"),
                    simulated_available=v.get("available"),
                    policies=v.get("policies", {}),
                    tags=v.get("tags", []),
                )
            )
        return out  # small curated set; ranking/truncation happens in the discovery agent

    def covers_location(self, location: str | None) -> bool:
        if not location:
            return False
        loc = location.lower()
        return any(city in loc for city in ("san jose", "santa clara", "campbell", "los gatos", "bay area"))
