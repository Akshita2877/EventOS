"""LLM provider abstraction.

The LLM is used only for language tasks (extraction, intent classification, drafting).
It never performs arithmetic or makes commitments. Every call can fail; callers must
fall back to deterministic logic and record the degradation.
"""

from __future__ import annotations

import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any

log = logging.getLogger("eventos.llm")


class LLMError(RuntimeError):
    pass


class LLMProvider(ABC):
    name: str = "base"

    @property
    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        """Return the model's text. Raise ``LLMError`` on any failure."""

    def complete_json(self, system: str, user: str, max_tokens: int = 800) -> dict[str, Any]:
        text = self.complete(
            system + "\nRespond with a single JSON object only. No prose, no code fences.",
            user,
            max_tokens=max_tokens,
        )
        return parse_json_object(text)


def parse_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMError("no JSON object in LLM response")
    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON from LLM: {exc}") from exc
    if not isinstance(obj, dict):
        raise LLMError("LLM JSON was not an object")
    return obj


class NullLLMProvider(LLMProvider):
    """Used when no API key is configured. Always unavailable."""

    name = "none"

    @property
    def available(self) -> bool:
        return False

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        raise LLMError("no LLM configured (set ASI1_API_KEY)")


class ASI1Provider(LLMProvider):
    """ASI:One LLM via its OpenAI-compatible endpoint (https://api.asi1.ai/v1)."""

    name = "asi1"

    def __init__(self, api_key: str, model: str, base_url: str, timeout_s: float = 25.0):
        from openai import OpenAI

        self.model = model
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=1)

    @property
    def available(self) -> bool:
        return True

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        try:
            resp = self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_tokens=max_tokens,
                temperature=0,
            )
        except Exception as exc:  # network, auth, rate limit...
            log.warning("ASI1 call failed: %s", exc)
            raise LLMError(f"ASI1 request failed: {type(exc).__name__}: {exc}") from exc
        content = resp.choices[0].message.content if resp.choices else None
        if not content:
            raise LLMError("ASI1 returned an empty response")
        return content


def build_llm_provider(settings) -> LLMProvider:
    if settings.asi1_api_key:
        return ASI1Provider(
            settings.asi1_api_key,
            settings.asi1_model,
            settings.asi1_base_url,
            settings.llm_timeout_s,
        )
    return NullLLMProvider()
