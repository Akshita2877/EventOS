"""Business-discovery providers.

* ``GooglePlacesProvider`` - live results from the Google Places API (New) Text Search.
* ``DemoVendorProvider``   - fictional, clearly labeled demo vendors from demo/sample_vendors.json.

Providers return raw ``VendorCandidate`` objects; ranking/filtering lives in the discovery agent.
"""

from __future__ import annotations

import asyncio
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
        "places.photos",
        "places.editorialSummary",
    ]
)

CATEGORY_QUERIES: dict[str, str] = {
    "venue": "wedding venue",
    "catering": "wedding catering",
    "photography": "wedding photographer",
    "decor": "wedding florist",
    "videography": "wedding videographer",
    "decorator": "wedding decorator",
    "planner": "wedding planner",
    "lighting": "event lighting rental",
    "rentals": "event furniture rentals",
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
    description: str | None = None  # Google editorialSummary text
    photo_name: str | None = None  # Places photo resource name
    photo_attribution: str | None = None  # required by Google when the photo is shown
    image_url: str | None = None  # resolved, key-free photo URL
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
                    description=(p.get("editorialSummary") or {}).get("text"),
                    **self._photo_fields(p),
                )
            )
        out = [c for c in out if c.external_id]
        await self._resolve_photos(out)
        return out

    @staticmethod
    def _photo_fields(place: dict) -> dict:
        photos = place.get("photos") or []
        if not photos:
            return {}
        first = photos[0]
        authors = [a.get("displayName") for a in first.get("authorAttributions", []) if a.get("displayName")]
        return {"photo_name": first.get("name"), "photo_attribution": ", ".join(authors) or None}

    async def _resolve_photos(self, cands: list[VendorCandidate]) -> None:
        """Turn photo resource names into key-free URLs (skipHttpRedirect returns photoUri).

        Never puts the API key in a URL that leaves this process. Photo failures never fail the search.
        """
        todo = [c for c in cands if c.photo_name]
        if not todo:
            return
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            async def one(c: VendorCandidate) -> None:
                try:
                    r = await client.get(
                        f"https://places.googleapis.com/v1/{c.photo_name}/media",
                        params={"maxWidthPx": 480, "skipHttpRedirect": "true"},
                        headers={"X-Goog-Api-Key": self._api_key},
                    )
                    uri = r.json().get("photoUri") if r.status_code == 200 else None
                    if uri and self._api_key not in uri:
                        c.image_url = uri
                except (httpx.HTTPError, ValueError) as exc:
                    log.info("photo lookup failed for %s: %s", c.name, exc)

            await asyncio.gather(*(one(c) for c in todo))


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
