"""Event Understanding Agent.

Turns natural language into a validated ``EventBrief``. Uses the LLM when configured and
always runs a deterministic parser as well (fills gaps / serves as the fallback). Never
asks for information that is already stored on the event.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from eventos.integrations.llm_provider import LLMError, LLMProvider
from eventos.models.event import FIELD_QUESTIONS, EventBrief, EventStatus, EventType

log = logging.getLogger("eventos.understanding")

MONTHS = {
    m: i
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june", "july", "august",
         "september", "october", "november", "december"],
        start=1,
    )
}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

KNOWN_CITIES = {
    "san jose": "San Jose, California",
    "san francisco": "San Francisco, California",
    "santa clara": "Santa Clara, California",
    "palo alto": "Palo Alto, California",
    "oakland": "Oakland, California",
    "los angeles": "Los Angeles, California",
    "san diego": "San Diego, California",
    "sacramento": "Sacramento, California",
    "los gatos": "Los Gatos, California",
    "campbell": "Campbell, California",
    "new york": "New York, New York",
    "seattle": "Seattle, Washington",
    "austin": "Austin, Texas",
    "chicago": "Chicago, Illinois",
}

EVENT_TYPE_WORDS = {
    EventType.WEDDING: ["wedding", "marriage", "nuptial", "reception", "elopement"],
    EventType.BIRTHDAY: ["birthday", "bday", "quinceañera", "quinceanera", "sweet sixteen"],
    EventType.CORPORATE: ["corporate", "offsite", "company party", "team event", "gala"],
    EventType.CONFERENCE: ["conference", "summit", "symposium", "meetup"],
}

DIETARY_WORDS = {
    "vegetarian": "vegetarian",
    "vegan": "vegan",
    "gluten-free": "gluten-free",
    "gluten free": "gluten-free",
    "halal": "halal",
    "kosher": "kosher",
    "nut-free": "nut-free",
    "nut free": "nut-free",
    "dairy-free": "dairy-free",
    "dairy free": "dairy-free",
    "jain": "jain",
}

VENUE_PREF_WORDS = ["outdoor", "indoor", "garden", "ballroom", "vineyard", "winery", "beach",
                    "rooftop", "barn", "estate", "lakeside", "historic"]

COLOR_WORDS = ["pastel pink", "blush", "blush pink", "ivory", "sage green", "sage", "white",
               "gold", "champagne", "navy", "burgundy", "dusty blue", "lavender", "peach",
               "emerald", "terracotta", "black", "silver", "cream", "mauve", "coral",
               "pink", "green", "blue", "red", "purple", "yellow", "orange"]

NOT_LOCATION = set(MONTHS) | {"monday", "tuesday", "wednesday", "thursday", "friday",
                              "saturday", "sunday", "spring", "summer", "fall", "autumn",
                              "winter", "usd", "the", "a", "an", "our", "my"}

LLM_SYSTEM = """You extract event-planning details from a user's message.
Return JSON with exactly these keys (use null or [] when the user did not state it):
event_type (one of: wedding, birthday, corporate, conference, other), event_name,
location (city, state), date (YYYY-MM-DD), guest_count (integer), budget (number),
currency (ISO code), theme, color_palette (list), venue_preferences (list),
dietary_requirements (list), accessibility_requirements (list), other_constraints (list).
Only extract what the user explicitly stated. Never invent values."""

SCALAR_FIELDS = ("event_type", "event_name", "location", "date", "guest_count", "budget",
                 "currency", "theme")
LIST_FIELDS = ("color_palette", "venue_preferences", "dietary_requirements",
               "accessibility_requirements", "other_constraints")


@dataclass
class UnderstandingResult:
    brief: EventBrief
    updated_fields: list[str]
    missing_fields: list[str]
    questions: list[str]
    mode: str  # "llm+rules" | "rules"
    rejected: dict[str, str] = field(default_factory=dict)  # field -> reason
    degraded_reason: str | None = None


# --------------------------------------------------------------------------- parsing
def _to_decimal(num: str, suffix: str | None) -> Decimal | None:
    try:
        value = Decimal(num.replace(",", ""))
    except InvalidOperation:
        return None
    if suffix:
        s = suffix.lower()
        if s == "k":
            value *= 1000
        elif s in ("m", "million"):
            value *= 1_000_000
    return value


def parse_budget(text: str) -> tuple[Decimal | None, str | None]:
    currency = None
    for sym, code in (("$", "USD"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR")):
        if sym in text:
            currency = code
            break
    patterns = [
        r"budget\s*(?:of|is|to|:|=|around|about|~)?\s*(?:usd\s*)?[$€£₹]?\s*([\d][\d,]*(?:\.\d+)?)\s*(k|m|million)?\b",
        r"[$€£₹]\s*([\d][\d,]*(?:\.\d+)?)\s*(k|m|million)?\b",
        r"\b([\d][\d,]*(?:\.\d+)?)\s*(k|m)?\s*(?:usd|dollars)\b",
        r"\b([\d][\d,]*(?:\.\d+)?)\s*(k)?\s+budget\b",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            value = _to_decimal(m.group(1), m.group(2))
            if value is not None and value > 0:
                return value, currency or ("USD" if re.search(r"usd|dollar", text, re.I) else currency)
    return None, currency


def parse_guest_count(text: str) -> int | None:
    m = re.search(
        r"\b(\d[\d,]*)\s*(?:\+\s*)?(?:guests?|people|persons|attendees|pax|invitees|heads)\b",
        text,
        re.I,
    )
    if not m:
        m = re.search(r"guest\s*(?:count|list)\s*(?:of|is|to|:|=)?\s*(\d[\d,]*)", text, re.I)
    if m:
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            return None
    return None


def parse_date(text: str) -> date | None:
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", text)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))
    m = re.search(rf"\b({month_names})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d{{2}})\b", text, re.I)
    if m:
        return _safe_date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_names})\.?,?\s+(20\d{{2}})\b", text, re.I)
    if m:
        return _safe_date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", text)  # US format MM/DD/YYYY
    if m:
        return _safe_date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
    return None


def _safe_date(y: int, mo: int, d: int) -> date | None:
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_location(text: str) -> str | None:
    low = text.lower()
    for key, full in KNOWN_CITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", low):
            return full
    m = re.search(
        r"\b(?:in|at|near)\s+([A-Z][a-zA-Z.'-]+(?:\s+[A-Z][a-zA-Z.'-]+){0,3})"
        r"(?:,\s*([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?|[A-Z]{2}))?",
        text,
    )
    if m and m.group(1).split()[0].lower() not in NOT_LOCATION:
        return m.group(1) + (f", {m.group(2)}" if m.group(2) else "")
    return None


def parse_event_type(text: str) -> EventType | None:
    low = text.lower()
    for et, words in EVENT_TYPE_WORDS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words):
            return et
    return None


THEME_STOP = {"plan", "planning", "want", "big", "small", "nice", "new", "great", "the", "my",
              "our", "to", "for", "help", "organize", "have", "host", "simple", "perfect",
              # question / negation words ("I don't know what decor theme I want")
              "what", "which", "any", "no", "some", "a", "decor", "know", "sure", "idea", "kind", "type", "theme", "themed"}


def parse_theme(text: str) -> str | None:
    m = re.search(r"\btheme\s*(?:is|:|of|=)\s*([a-zA-Z][a-zA-Z \-]{2,40}?)(?:[.,;!]|$)", text, re.I)
    if m:
        return m.group(1).strip().lower()
    m = re.search(
        r"\b(?:a|an|our|my)\s+((?:[a-zA-Z-]+\s+){1,3}?)(?:themed\s+)?"
        r"(?:wedding|party|celebration|reception|event|birthday|gala)\b",
        text,
        re.I,
    )
    if m:
        words = [w for w in m.group(1).lower().split() if w not in THEME_STOP and not w.isdigit()]
        if words:
            return " ".join(words)
    m = re.search(r"\b([a-zA-Z-]+(?:\s+[a-zA-Z-]+)?)\s+theme\b", text, re.I)
    if m and not set(m.group(1).lower().split()) & THEME_STOP:
        return m.group(1).lower()
    return None


def parse_colors(text: str) -> list[str]:
    m = re.search(r"colou?rs?(?:\s+palette)?\s*(?:are|is|of|:|=|-)?\s*(.+?)(?:[.;!\n]|$)", text, re.I)
    segment = m.group(1) if m else ""
    found: list[str] = []
    if segment:
        for part in re.split(r",|/|\band\b|&", segment):
            part = part.strip().lower()
            if part and len(part) <= 30:
                found.append(part)
        return found
    low = text.lower()
    for c in sorted(COLOR_WORDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(c)}\b", low) and not any(c in f for f in found):
            found.append(c)
    return found


def parse_keywords(text: str, mapping: dict[str, str]) -> list[str]:
    low = text.lower()
    out: list[str] = []
    for k, v in mapping.items():
        if re.search(rf"\b{re.escape(k)}\b", low) and v not in out:
            out.append(v)
    return out


def rule_based_extract(text: str) -> dict[str, Any]:
    budget, currency = parse_budget(text)
    fields: dict[str, Any] = {
        "event_type": parse_event_type(text),
        "location": parse_location(text),
        "date": parse_date(text),
        "guest_count": parse_guest_count(text),
        "budget": budget,
        "currency": currency,
        "theme": parse_theme(text),
        "color_palette": parse_colors(text) if re.search(r"colou?r|palette", text, re.I) else [],
        "venue_preferences": [w for w in VENUE_PREF_WORDS if re.search(rf"\b{w}\b", text.lower())],
        "dietary_requirements": parse_keywords(text, DIETARY_WORDS),
        "accessibility_requirements": (
            ["wheelchair accessible"] if re.search(r"wheelchair|accessib|mobility", text, re.I) else []
        ),
    }
    m = re.search(r"\b(?:called|named)\s+[\"“']([^\"”']{3,60})[\"”']", text)
    if m:
        fields["event_name"] = m.group(1).strip()
    return {k: v for k, v in fields.items() if v not in (None, [], "")}


def has_event_details(text: str) -> bool:
    found = rule_based_extract(text)
    found.pop("currency", None)
    return bool(found)


# ------------------------------------------------------------------- agent
class EventUnderstandingAgent:
    def __init__(self, llm: LLMProvider, today: date | None = None):
        self.llm = llm
        self._today = today

    @property
    def today(self) -> date:
        return self._today or date.today()

    def _llm_extract(self, text: str, existing: EventBrief | None) -> dict[str, Any]:
        context = ""
        if existing:
            known = existing.model_dump(mode="json", exclude={"created_at", "status", "event_id"})
            context = f"\nAlready known about this event (do not repeat unless changed): {known}"
        data = self.llm.complete_json(LLM_SYSTEM, f"Message: {text}{context}")
        return {k: v for k, v in data.items() if k in SCALAR_FIELDS + LIST_FIELDS and v not in (None, [], "")}

    def understand(
        self, text: str, existing: EventBrief | None = None, new_event_id: str | None = None
    ) -> UnderstandingResult:
        rules = rule_based_extract(text)
        mode = "rules"
        degraded: str | None = None
        extracted = dict(rules)
        if self.llm.available:
            try:
                llm_fields = self._llm_extract(text, existing)
                # LLM wins where it produced a value; rules fill the gaps.
                extracted = {**rules, **llm_fields}
                mode = "llm+rules"
            except LLMError as exc:
                degraded = f"LLM extraction unavailable, used deterministic parser ({exc})"
        return self.merge(existing, extracted, mode=mode, degraded_reason=degraded, new_event_id=new_event_id)

    def merge(
        self,
        existing: EventBrief | None,
        extracted: dict[str, Any],
        *,
        mode: str = "rules",
        degraded_reason: str | None = None,
        new_event_id: str | None = None,
    ) -> UnderstandingResult:
        if existing:
            brief = existing.model_copy(deep=True)
        else:
            brief = EventBrief(event_id=new_event_id) if new_event_id else EventBrief()
        updated: list[str] = []
        rejected: dict[str, str] = {}

        for name in SCALAR_FIELDS:
            if name not in extracted:
                continue
            value = extracted[name]
            candidate = brief.model_dump()
            candidate[name] = value
            try:
                validated = EventBrief.model_validate(candidate)
            except ValidationError as exc:
                rejected[name] = exc.errors()[0].get("msg", "invalid value")
                continue
            new_value = getattr(validated, name)
            if name == "date" and new_value is not None and new_value < self.today:
                rejected[name] = f"{new_value.isoformat()} is in the past"
                continue
            if name == "currency" and existing is not None and not extracted.get("budget"):
                continue  # don't flip currency on a message that only mentions a symbol
            if getattr(brief, name) != new_value:
                setattr(brief, name, new_value)
                updated.append(name)

        for name in LIST_FIELDS:
            values = extracted.get(name)
            if not values:
                continue
            if isinstance(values, str):
                values = [values]
            merged = list(getattr(brief, name)) + [str(v) for v in values]
            cleaned = EventBrief.model_validate({**brief.model_dump(), name: merged})
            if getattr(cleaned, name) != getattr(brief, name):
                setattr(brief, name, getattr(cleaned, name))
                updated.append(name)

        missing = brief.missing_fields()
        if not missing and brief.status == EventStatus.NEEDS_INFO:
            brief.status = EventStatus.PLANNING
        elif missing:
            brief.status = EventStatus.NEEDS_INFO
        questions = [FIELD_QUESTIONS[f] for f in missing]
        for f, reason in rejected.items():
            if f in FIELD_QUESTIONS:
                questions.append(f"I couldn't accept the {f.replace('_', ' ')} ({reason}). {FIELD_QUESTIONS[f]}")
        return UnderstandingResult(
            brief=brief,
            updated_fields=updated,
            missing_fields=missing,
            questions=list(dict.fromkeys(questions)),
            mode=mode,
            rejected=rejected,
            degraded_reason=degraded_reason,
        )

