"""Image-search providers for the Inspiration Studio.

* ``PixabayProvider``   - primary (https://pixabay.com/api/docs/). Needs PIXABAY_API_KEY.
* ``OpenverseProvider`` - keyless Creative Commons fallback (https://api.openverse.org), clearly labeled.

Pixabay terms honoured here:
- requests are cached for 24 hours (in-process TTL cache keyed by request parameters);
- returned URLs are used only to temporarily display results; mood boards store image ids and
  refresh URLs through the API (``get``) instead of reusing stale links;
- results are always shown with their source ("from Pixabay") and contributor;
- the API key is only ever sent in the request to Pixabay and never appears in returned data.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any

import httpx

from eventos.models.inspiration_studio import StudioImage

log = logging.getLogger("eventos.images")

CACHE_TTL_S = 24 * 3600
PIXABAY_URL = "https://pixabay.com/api/"
OPENVERSE_URL = "https://api.openverse.org/v1/images/"


class ImageProviderError(RuntimeError):
    pass


class ImageRateLimited(ImageProviderError):
    pass


class ImageSearchProvider(ABC):
    name = "base"
    label = "base"  # user-facing source label
    url_ttl_s: float | None = None  # display URLs expire after this many seconds (None = stable)

    def __init__(self, timeout_s: float = 12.0, transport: httpx.BaseTransport | None = None):
        self._timeout = timeout_s
        self._transport = transport
        self._cache: dict[tuple, tuple[float, Any]] = {}

    def _cached_get(self, url: str, params: dict[str, Any]) -> Any:
        key = (url, tuple(sorted((k, str(v)) for k, v in params.items() if k != "key")))
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.get(url, params=params, headers={"User-Agent": "EventOS/0.1"})
        except httpx.HTTPError as exc:
            raise ImageProviderError(f"{self.label} request failed ({type(exc).__name__})") from exc
        if resp.status_code == 429:
            raise ImageRateLimited(f"{self.label} rate limit reached; try again in a minute")
        if resp.status_code != 200:
            raise ImageProviderError(f"{self.label} returned HTTP {resp.status_code}: {resp.text[:120]}")
        data = resp.json()
        self._cache[key] = (time.time(), data)
        return data

    @abstractmethod
    def search(self, query: str, page: int = 1, per_page: int = 15) -> list[StudioImage]: ...

    @abstractmethod
    def get(self, image_id: str) -> StudioImage | None:
        """Re-fetch one image by id (fresh display URL)."""

    def is_stale(self, image: StudioImage) -> bool:
        if self.url_ttl_s is None:
            return False
        return time.time() - image.fetched_at.timestamp() > self.url_ttl_s


class PixabayProvider(ImageSearchProvider):
    name = "pixabay"
    label = "Pixabay"
    url_ttl_s = 20 * 3600  # webformatURL is valid for 24h; refresh a little early

    def __init__(self, api_key: str, **kw):
        super().__init__(**kw)
        self._key = api_key

    def _to_image(self, hit: dict) -> StudioImage:
        user, uid = hit.get("user"), hit.get("user_id")
        return StudioImage(
            image_id=str(hit["id"]),
            provider=self.name,
            preview_url=hit.get("webformatURL") or hit.get("previewURL", ""),
            source_url=hit.get("pageURL", "https://pixabay.com"),
            tags=[t.strip() for t in (hit.get("tags") or "").split(",") if t.strip()],
            photographer=user,
            photographer_url=f"https://pixabay.com/users/{user}-{uid}/" if user and uid else None,
            license="Pixabay Content License",
            license_url="https://pixabay.com/service/license-summary/",
        )

    def search(self, query: str, page: int = 1, per_page: int = 15) -> list[StudioImage]:
        params = {"key": self._key, "q": query[:100], "image_type": "photo", "orientation": "horizontal",
                  "safesearch": "true", "per_page": max(3, min(per_page, 200)), "page": page}
        data = self._cached_get(PIXABAY_URL, params)
        return [self._to_image(h) for h in data.get("hits", []) if h.get("id")]

    def get(self, image_id: str) -> StudioImage | None:
        data = self._cached_get(PIXABAY_URL, {"key": self._key, "id": image_id})
        hits = data.get("hits") or []
        return self._to_image(hits[0]) if hits else None


class OpenverseProvider(ImageSearchProvider):
    """Keyless Creative Commons search. Anonymous use is rate limited."""

    name = "openverse"
    label = "Openverse (Creative Commons)"

    def _to_image(self, r: dict) -> StudioImage:
        lic = " ".join(x for x in ("CC", (r.get("license") or "").upper(), r.get("license_version") or "") if x)
        return StudioImage(
            image_id=str(r["id"]),
            provider=self.name,
            preview_url=r.get("url") or r.get("thumbnail", ""),
            source_url=r.get("foreign_landing_url") or r.get("url", ""),
            tags=[t["name"] for t in (r.get("tags") or []) if isinstance(t, dict) and t.get("name")][:12],
            caption=(r.get("title") or "").strip() or None,
            photographer=r.get("creator"),
            photographer_url=r.get("creator_url"),
            license=lic if r.get("license") else None,
            license_url=r.get("license_url"),
        )

    def search(self, query: str, page: int = 1, per_page: int = 15) -> list[StudioImage]:
        data = self._cached_get(OPENVERSE_URL, {"q": query[:200], "page": page, "page_size": min(per_page, 20),
                                                "mature": "false"})
        return [self._to_image(r) for r in data.get("results", []) if r.get("id")]

    def get(self, image_id: str) -> StudioImage | None:
        try:
            data = self._cached_get(f"{OPENVERSE_URL}{image_id}/", {})
        except ImageProviderError:
            return None
        return self._to_image(data) if data.get("id") else None


def build_image_provider(settings) -> ImageSearchProvider:
    choice = settings.image_provider
    if choice == "pixabay" or (choice == "auto" and settings.pixabay_api_key):
        if not settings.pixabay_api_key:
            raise ImageProviderError("PIXABAY_API_KEY is not set (EVENTOS_IMAGE_PROVIDER=pixabay)")
        return PixabayProvider(settings.pixabay_api_key)
    return OpenverseProvider()
