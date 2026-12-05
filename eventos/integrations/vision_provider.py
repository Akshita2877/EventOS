"""Vision provider abstraction for inspiration images.

Uses the ASI:One OpenAI-compatible endpoint with an ``image_url`` content part. Whether a
given ASI model accepts images is not guaranteed by the docs we verified, so every failure
is surfaced as ``VisionError`` and the caller falls back to asking for a text description.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

from eventos.integrations.llm_provider import LLMError, parse_json_object

log = logging.getLogger("eventos.vision")

VISION_PROMPT = (
    "You analyze event inspiration images. Return JSON with keys: style_keywords (list), "
    "colors (list of color names), decor_elements (list), flowers (list), venue_aesthetic "
    "(list), mood (string). Only describe what is visible; do not guess brands or places."
)


class VisionError(RuntimeError):
    pass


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
