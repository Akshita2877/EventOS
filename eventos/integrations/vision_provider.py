"""Vision provider abstraction for inspiration images.

Uses the ASI:One OpenAI-compatible endpoint with an ``image_url`` content part. Verified
behaviour: ``asi1`` analyzes images sent as base64 data URLs, but only fetches remote URLs
from res.cloudinary.com, so other images are downloaded and inlined first (``load_image``).
Every failure surfaces as ``VisionError`` and the caller asks for a text description.
"""

from __future__ import annotations

import base64
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from eventos.integrations.llm_provider import LLMError, parse_json_object

log = logging.getLogger("eventos.vision")

VISION_PROMPT = (
    "You analyze event inspiration images (weddings, parties). Return JSON with keys: "
    "style_keywords (e.g. romantic, rustic, boho, modern, glam, garden), colors (color names), "
    "decor_elements (e.g. floral arch, candles, string lights), flowers (flower names), "
    "venue_aesthetic (e.g. outdoor garden, ballroom, barn), mood (one short sentence). "
    "Every list item must be a short 1-3 word phrase. Use an empty list when nothing applies; "
    "never write 'none'. Only describe what is visible; do not guess brands or places."
)


class VisionError(RuntimeError):
    pass


MAX_IMAGE_BYTES = 5 * 1024 * 1024
# The ASI:One API only fetches image URLs from this host itself; anything else is sent as a data URL.
ASI1_FETCHABLE_HOSTS = ("res.cloudinary.com",)


@dataclass(frozen=True)
class ImageRef:
    """An image attached to a chat message."""

    uri: str
    resource_id: str | None = None
    mime_type: str | None = None


def _data_url(content: bytes, mime_type: str) -> str:
    if not mime_type.startswith("image/"):
        raise VisionError(f"attachment is not an image ({mime_type})")
    if len(content) > MAX_IMAGE_BYTES:
        raise VisionError(f"image is too large ({len(content) // 1024} KB; limit {MAX_IMAGE_BYTES // 1024 // 1024} MB)")
    return f"data:{mime_type};base64,{base64.b64encode(content).decode()}"


def load_image(ref: ImageRef, agentverse_api_key: str | None = None) -> str:
    """Return something the vision model accepts: a data URL (or a URL on an allowed host).

    * http(s) URLs are downloaded and inlined.
    * agent-storage references are downloaded from Agentverse storage with the API key
      (best effort: the docs only show outbound use of Agentverse storage).
    """
    uri = ref.uri.strip()
    if uri.startswith("data:image/"):
        return uri
    scheme = urlparse(uri).scheme
    if scheme in ("http", "https"):
        if urlparse(uri).netloc in ASI1_FETCHABLE_HOSTS:
            return uri
        try:
            resp = httpx.get(uri, timeout=15, follow_redirects=True, headers={"User-Agent": "EventOS/0.1"})
        except httpx.HTTPError as exc:
            raise VisionError(f"could not download the image ({type(exc).__name__})") from exc
        if resp.status_code != 200:
            raise VisionError(f"could not download the image (HTTP {resp.status_code})")
        mime = (resp.headers.get("content-type") or ref.mime_type or "").split(";")[0].strip()
        return _data_url(resp.content, mime)
    if ref.resource_id and agentverse_api_key:
        from uagents_core.config import AgentverseConfig
        from uagents_core.storage import ExternalStorage

        try:
            data = ExternalStorage(api_token=agentverse_api_key,
                                   storage_url=AgentverseConfig().storage_endpoint).download(ref.resource_id)
            content = base64.b64decode(data["contents"])
        except Exception as exc:  # noqa: BLE001
            raise VisionError(f"could not read the image from Agentverse storage ({exc})") from exc
        return _data_url(content, data.get("mime_type") or ref.mime_type or "")
    raise VisionError("the image link could not be read")


class VisionProvider(ABC):
    name = "base"

    @property
    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def analyze_image(self, image_url: str) -> dict[str, Any]: ...


class NullVisionProvider(VisionProvider):
    name = "none"

    @property
    def available(self) -> bool:
        return False

    def analyze_image(self, image_url: str) -> dict[str, Any]:
        raise VisionError("no vision provider configured (set ASI1_API_KEY)")


class ASI1VisionProvider(VisionProvider):
    name = "asi1_vision"

    def __init__(self, api_key: str, model: str, base_url: str, timeout_s: float = 30.0):
        from openai import OpenAI

        self.model = model
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=1)

    @property
    def available(self) -> bool:
        return True

    def analyze_image(self, image_url: str) -> dict[str, Any]:
        try:
            resp = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": VISION_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Analyze this inspiration image."},
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    },
                ],
                max_tokens=600,
                temperature=0,
            )
            content = resp.choices[0].message.content if resp.choices else None
            if not content:
                raise VisionError("vision model returned an empty response")
            return parse_json_object(content)
        except (LLMError, VisionError) as exc:
            raise VisionError(str(exc)) from exc
        except Exception as exc:
            log.warning("vision call failed: %s", exc)
            raise VisionError(f"vision request failed: {type(exc).__name__}: {exc}") from exc


def build_vision_provider(settings) -> VisionProvider:
    if settings.asi1_api_key:
        return ASI1VisionProvider(
            settings.asi1_api_key, settings.asi1_model, settings.asi1_base_url, settings.llm_timeout_s
        )
    return NullVisionProvider()
