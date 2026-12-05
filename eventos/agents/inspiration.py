"""Inspiration Analysis Agent.

Builds a structured style profile from a text description (LLM + vocabulary matching),
an image (vision model, when it works), or a clearly labeled SAMPLE profile.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from eventos.config import DEMO_DIR
from eventos.integrations.llm_provider import LLMError, LLMProvider
from eventos.integrations.vision_provider import VisionError, VisionProvider
from eventos.models.event import InspirationProfile, InspirationSource

STYLES = ["romantic", "rustic", "boho", "bohemian", "modern", "minimalist", "glam", "classic",
          "vintage", "elegant", "whimsical", "industrial", "tropical", "garden", "natural",
          "airy", "soft", "moody", "luxurious", "chic", "traditional"]
COLORS = ["pastel pink", "blush", "ivory", "sage green", "sage", "white", "gold", "champagne",
          "navy", "burgundy", "dusty blue", "lavender", "peach", "emerald", "terracotta",
          "cream", "mauve", "coral", "silver", "black", "greenery"]
FLOWERS = ["peonies", "peony", "roses", "garden roses", "ranunculus", "hydrangeas", "eucalyptus",
           "baby's breath", "tulips", "orchids", "lilies", "dahlias", "wildflowers", "lavender",
           "sunflowers", "anemones", "magnolia"]
DECOR = ["floral arch", "arch", "string lights", "fairy lights", "lanterns", "candles",
         "hanging greenery", "draping", "chandeliers", "linen", "table runners", "neon sign",
         "flower wall", "centerpieces", "candle lanterns", "fire pit", "lounge furniture"]
VENUE_AESTHETICS = ["garden", "outdoor garden", "terrace", "lawn", "vineyard", "barn", "ballroom",
                    "rooftop", "beach", "conservatory", "greenhouse", "estate", "courtyard", "loft"]

LLM_SYSTEM = """You turn an event-style description into JSON with keys:
style_keywords, colors, decor_elements, flowers, venue_aesthetic (all lists of short phrases),
mood (short string). Only include what the description states or directly implies."""


def _match(text: str, vocab: list[str]) -> list[str]:
    low = text.lower()
    found: list[str] = []
    for term in sorted(vocab, key=len, reverse=True):
        if re.search(rf"\b{re.escape(term)}\b", low) and not any(term in f for f in found):
            found.append(term)
    return found


def _hints(p: InspirationProfile) -> dict[str, list[str]]:
    return {
        "venue": (p.venue_aesthetic + p.style_keywords)[:4],
        "decor": (p.flowers + p.decor_elements + p.colors)[:5],
        "photography": p.style_keywords[:3],
        "catering": [w for w in p.style_keywords if w in ("garden", "rustic", "elegant", "modern")][:2],
    }


@dataclass
class InspirationResult:
    profile: InspirationProfile | None
    message: str | None = None
    degraded_reason: str | None = None


class InspirationAgent:
    def __init__(self, llm: LLMProvider, vision: VisionProvider):
        self.llm = llm
        self.vision = vision

    def _finish(self, p: InspirationProfile) -> InspirationProfile:
        return p.model_copy(update={"vendor_hints": _hints(p)})

    def from_text(self, event_id: str, text: str) -> InspirationResult:
        rules = {
            "style_keywords": _match(text, STYLES),
            "colors": _match(text, COLORS),
            "decor_elements": _match(text, DECOR),
            "flowers": _match(text, FLOWERS),
            "venue_aesthetic": _match(text, VENUE_AESTHETICS),
        }
        mode, degraded, mood = "rule_based", None, None
        if self.llm.available:
            try:
                data = self.llm.complete_json(LLM_SYSTEM, text)
                for k in rules:
                    vals = data.get(k) or []
                    if isinstance(vals, str):
                        vals = [vals]
                    rules[k] = list(dict.fromkeys([str(v).lower() for v in vals] + rules[k]))
                mood = data.get("mood") if isinstance(data.get("mood"), str) else None
                mode = "llm"
            except LLMError as exc:
                degraded = f"LLM unavailable for inspiration; used vocabulary matching ({exc})"
        if not any(rules.values()):
            return InspirationResult(
                None, "I couldn't find style details in that description. Try mentioning colors, "
                "flowers, decor or venue style.", degraded
            )
        profile = InspirationProfile(event_id=event_id, source=InspirationSource.TEXT, analysis_mode=mode,
                                     raw_input=text[:1000], mood=mood, **rules)
        return InspirationResult(self._finish(profile), degraded_reason=degraded)

    def from_image(self, event_id: str, image_url: str) -> InspirationResult:
        if not self.vision.available:
            return InspirationResult(None, "Image analysis needs ASI1_API_KEY. Please describe the look in text instead.",
                                     "no vision provider configured")
        try:
            data = self.vision.analyze_image(image_url)
        except VisionError as exc:
            return InspirationResult(
                None, "I couldn't analyze that image. Please describe the colors, flowers and decor in text.",
                f"vision analysis failed: {exc}",
            )
        fields = {k: [str(v).lower() for v in (data.get(k) or [])] for k in
                  ("style_keywords", "colors", "decor_elements", "flowers", "venue_aesthetic")}
        profile = InspirationProfile(event_id=event_id, source=InspirationSource.IMAGE, analysis_mode="vision_llm",
                                     raw_input=image_url, mood=data.get("mood"), **fields)
        return InspirationResult(self._finish(profile))

    def sample(self, event_id: str) -> InspirationResult:
        with open(DEMO_DIR / "sample_inspiration.json", encoding="utf-8") as f:
            data = json.load(f)
        data.pop("_notice", None)
        profile = InspirationProfile(event_id=event_id, source=InspirationSource.SAMPLE, analysis_mode="sample",
                                     raw_input="SAMPLE inspiration profile (demo)",
                                     notes=["SAMPLE profile for demonstration; not derived from a real image."],
                                     **data)
        return InspirationResult(self._finish(profile))
