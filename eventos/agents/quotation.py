"""Quotation Intelligence Agent.

Normalizes quotes into one schema, flags missing information, and compares quotes on
value (price, inclusions, completeness, compatibility) rather than price alone.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from eventos.agents.budget import money, quote_breakdown
from eventos.config import DEMO_DIR
from eventos.integrations.llm_provider import LLMError, LLMProvider
from eventos.models.booking import CompatibilityStatus
from eventos.models.event import EventBrief
from eventos.models.quotation import Quotation, QuoteBreakdown, QuoteStatus
from eventos.models.vendor import DataSource, PriceBasis, Vendor

BASE_EXPECTED = ("price", "deposit_amount", "cancellation_terms", "included_services")
CATEGORY_EXPECTED = {
    "catering": ("tax_rate", "service_charge_rate"),
    "photography": ("service_duration_hours", "deliverables"),
    "decor": ("tax_rate",),
    "venue": ("service_duration_hours",),
}

_DECIMAL_FIELDS = ("base_price", "per_guest_price", "tax_rate", "service_charge_rate", "travel_charge",
                   "setup_charge", "delivery_charge", "overtime_rate_per_hour",
                   "expected_overtime_hours", "service_duration_hours", "deposit_amount")
_LIST_FIELDS = ("included_services", "deliverables", "exclusions")

QUOTE_LLM_SYSTEM = """Extract a vendor quotation into JSON with keys:
base_price (number or null), per_guest_price (number or null), guest_count_basis (int or null),
tax_rate (decimal fraction, e.g. 0.0925, or null), service_charge_rate (fraction or null),
travel_charge, setup_charge, delivery_charge, overtime_rate_per_hour (numbers or null),
service_duration_hours (number or null), deposit_amount (number or null),
included_services (list), deliverables (list), exclusions (list), cancellation_terms (string or null).
Only use values present in the text. Never invent numbers."""


def _dec(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None


def missing_fields_for(q: Quotation) -> list[str]:
    missing = []
    expected = BASE_EXPECTED + CATEGORY_EXPECTED.get(q.category.value, ())
    for f in expected:
        if f == "price":
            if q.base_price is None and q.per_guest_price is None:
                missing.append("price")
            continue
        value = getattr(q, f)
        if value is None or value == [] or value == "":
            missing.append(f)
    return missing


def normalize(
    raw: dict[str, Any],
    *,
    event_id: str,
    vendor: Vendor,
    status: QuoteStatus,
    price_basis: PriceBasis,
    source: str,
) -> Quotation:
    data: dict[str, Any] = {
        "event_id": event_id,
        "vendor_id": vendor.vendor_id,
        "vendor_name": vendor.name,
        "category": vendor.category,
        "status": status,
        "price_basis": price_basis,
        "source": source,
    }
    for f in _DECIMAL_FIELDS:
        if f in raw:
            data[f] = _dec(raw[f])
    for rate in ("tax_rate", "service_charge_rate"):
        if data.get(rate) is not None and data[rate] > 1:  # "20" meaning 20%
            data[rate] = data[rate] / 100
    if raw.get("guest_count_basis") not in (None, ""):
        data["guest_count_basis"] = int(raw["guest_count_basis"])
    for f in _LIST_FIELDS:
        v = raw.get(f) or []
        data[f] = [v] if isinstance(v, str) else [str(x) for x in v]
    if raw.get("cancellation_terms"):
        data["cancellation_terms"] = str(raw["cancellation_terms"])
    data["other_fees"] = {k: _dec(v) for k, v in (raw.get("other_fees") or {}).items() if _dec(v) is not None}
    q = Quotation.model_validate(data)
    return q.model_copy(update={"missing_fields": missing_fields_for(q)})


def regex_parse_quote(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    num = r"\$?\s*([\d][\d,]*(?:\.\d+)?)"
    if m := re.search(num + r"\s*(?:/|per)\s*(?:guest|person|head|plate)", text, re.I):
        out["per_guest_price"] = m.group(1)
    if m := re.search(r"(?:total|price|package|fee|base)\s*(?:is|of|:)?\s*" + num, text, re.I):
        out.setdefault("base_price", m.group(1))
    if m := re.search(r"deposit\s*(?:is|of|:)?\s*" + num, text, re.I):
        out["deposit_amount"] = m.group(1)
    if m := re.search(r"service\s*charge\s*(?:is|of|:)?\s*([\d.]+)\s*%", text, re.I):
        out["service_charge_rate"] = Decimal(m.group(1)) / 100
    if m := re.search(r"tax\s*(?:is|of|:)?\s*([\d.]+)\s*%", text, re.I):
        out["tax_rate"] = Decimal(m.group(1)) / 100
    if m := re.search(r"(\d+(?:\.\d+)?)\s*(?:hours|hrs|h)\b", text, re.I):
        out["service_duration_hours"] = m.group(1)
    if m := re.search(r"(?:includes?|including)\s*:?\s*(.+?)(?:\.|;|\n|$)", text, re.I):
        out["included_services"] = [s.strip() for s in re.split(r",|\band\b", m.group(1)) if s.strip()]
    if m := re.search(r"(?:excludes?|not included)\s*:?\s*(.+?)(?:\.|;|\n|$)", text, re.I):
        out["exclusions"] = [s.strip() for s in re.split(r",|\band\b", m.group(1)) if s.strip()]
    if m := re.search(r"cancell?ation\s*(?:policy|terms)?\s*:?\s*(.+?)(?:\n|$)", text, re.I):
        out["cancellation_terms"] = m.group(1).strip()
    return out


@dataclass
class QuoteAssessment:
    quote: Quotation
    breakdown: QuoteBreakdown
    value_score: float
    compatibility: str
    notes: list[str] = field(default_factory=list)


@dataclass
class QuoteComparison:
    category: str
    assessments: list[QuoteAssessment]
    recommended_quote_id: str | None
    cheapest_quote_id: str | None
    explanation: str
    differences: list[str] = field(default_factory=list)


class QuotationAgent:
    def __init__(self, llm: LLMProvider):
        self.llm = llm

    def parse_text(self, text: str) -> tuple[dict[str, Any], str]:
        """Return (raw fields, mode). Falls back to regex when the LLM is unavailable."""
        if self.llm.available:
            try:
                data = self.llm.complete_json(QUOTE_LLM_SYSTEM, text)
                return {k: v for k, v in data.items() if v not in (None, "", [])}, "llm"
            except LLMError:
                pass
        return regex_parse_quote(text), "regex"

    @staticmethod
    def sample_quotes() -> list[dict[str, Any]]:
        with open(DEMO_DIR / "sample_quotes.json", encoding="utf-8") as f:
            return json.load(f)["quotes"]

    def build_sample_quotes(self, event_id: str, vendors: list[Vendor], existing: list[Quotation]) -> list[Quotation]:
        """Simulated quotes for DEMO vendors only (idempotent: skips vendors already quoted)."""
        by_ext = {v.external_id: v for v in vendors if v.source == DataSource.DEMO}
        quoted = {q.vendor_id for q in existing if q.source == "demo_sample"}
        out = []
        for raw in self.sample_quotes():
            vendor = by_ext.get(raw["vendor_external_id"])
            if vendor is None or vendor.vendor_id in quoted:
                continue
            out.append(
                normalize(raw, event_id=event_id, vendor=vendor, status=QuoteStatus.SIMULATED,
                          price_basis=PriceBasis.SIMULATED, source="demo_sample")
            )
        return out

    def compare(
        self,
        brief: EventBrief,
        quotes: list[Quotation],
        compat_by_vendor: dict[str, CompatibilityStatus],
    ) -> QuoteComparison:
        if not quotes:
            raise ValueError("no quotes to compare")
        category = quotes[0].category.value
        rows = [(q, quote_breakdown(q, brief.guest_count)) for q in quotes]
        min_total = min(bd.total for _, bd in rows)
        max_incl = max(len(q.included_services) for q, _ in rows) or 1
        assessments: list[QuoteAssessment] = []
        for q, bd in rows:
            expected = len(BASE_EXPECTED + CATEGORY_EXPECTED.get(category, ()))
            compat = compat_by_vendor.get(q.vendor_id)
            compat_label = compat.value if compat else "NOT_EVALUATED"
            price_score = 40 * float(min_total / bd.total) if bd.total else 0
            coverage = 30 * len(q.included_services) / max_incl
            completeness = 20 * (1 - len(q.missing_fields) / expected)
            compat_score = {"COMPATIBLE": 10, "NEEDS_VERIFICATION": 5, "CONFLICT": 0}.get(compat_label, 5)
            notes = list(bd.assumptions)
            if q.missing_fields:
                notes.append("Missing: " + ", ".join(f.replace("_", " ") for f in q.missing_fields))
            if q.exclusions:
                notes.append("Excludes: " + ", ".join(q.exclusions))
            if compat_label == "CONFLICT":
                notes.append("Has a compatibility CONFLICT with the current plan.")
            assessments.append(
                QuoteAssessment(q, bd, round(price_score + coverage + completeness + compat_score, 1),
                                compat_label, notes)
            )
        assessments.sort(key=lambda a: a.value_score, reverse=True)
        cheapest = min(assessments, key=lambda a: a.breakdown.total)
        eligible = [a for a in assessments if a.compatibility != "CONFLICT"]
        best = eligible[0] if eligible else None

        if best is None:
            explanation = "Every quote conflicts with the current plan; resolve conflicts before choosing."
        elif best.quote.quote_id == cheapest.quote.quote_id:
            explanation = (f"{best.quote.vendor_name} is both the cheapest and the best overall value "
                           f"(score {best.value_score}).")
        else:
            diff = money(best.breakdown.total - cheapest.breakdown.total)
            explanation = (
                f"{best.quote.vendor_name} scores highest on value ({best.value_score}) even though "
                f"{cheapest.quote.vendor_name} is ${diff:,.2f} cheaper: it includes "
                f"{len(best.quote.included_services)} services vs {len(cheapest.quote.included_services)} "
                f"and is missing {len(best.quote.missing_fields)} key terms vs "
                f"{len(cheapest.quote.missing_fields)}."
            )
        differences = self._differences(assessments)
        return QuoteComparison(category, assessments, best.quote.quote_id if best else None,
                               cheapest.quote.quote_id, explanation, differences)

    @staticmethod
    def _differences(assessments: list[QuoteAssessment]) -> list[str]:
        if len(assessments) < 2:
            return []
        out = []
        all_incl = [set(s.lower() for s in a.quote.included_services) for a in assessments]
        for a, incl in zip(assessments, all_incl, strict=True):
            others = set().union(*(s for s in all_incl if s is not incl))
            unique = sorted(incl - others)
            if unique:
                out.append(f"Only {a.quote.vendor_name} includes: {', '.join(unique)}")
        return out
