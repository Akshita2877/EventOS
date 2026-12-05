from decimal import Decimal

from eventos.agents.quotation import QuotationAgent, normalize, regex_parse_quote
from eventos.integrations.llm_provider import NullLLMProvider
from eventos.models.quotation import QuoteStatus
from eventos.models.vendor import DataSource, PriceBasis, Vendor, VendorCategory

VENDOR = Vendor(event_id="e", name="Snap (DEMO)", category=VendorCategory.PHOTOGRAPHY, source=DataSource.DEMO,
                external_id="snap")


def test_normalize_flags_missing_fields_and_percentages():
    q = normalize({"base_price": "3,200", "service_charge_rate": 20}, event_id="e", vendor=VENDOR,
                  status=QuoteStatus.RECEIVED, price_basis=PriceBasis.VENDOR_QUOTED, source="t")
    assert q.base_price == Decimal("3200")
    assert q.service_charge_rate == Decimal("0.2")
    assert {"deposit_amount", "cancellation_terms", "included_services", "service_duration_hours",
            "deliverables"} <= set(q.missing_fields)


def test_missing_price_flagged():
    q = normalize({}, event_id="e", vendor=VENDOR, status=QuoteStatus.RECEIVED,
                  price_basis=PriceBasis.VENDOR_QUOTED, source="t")
    assert "price" in q.missing_fields


def test_regex_quote_parsing():
    raw = regex_parse_quote("Package total $4,000 for 8 hours. Deposit $1,000. Tax 9.25%. "
                            "Includes: online gallery, two shooters. Cancellation: retainer non-refundable")
    assert raw["base_price"] == "4,000" and raw["deposit_amount"] == "1,000"
    assert raw["tax_rate"] == Decimal("0.0925")
    assert "online gallery" in raw["included_services"]
    assert "non-refundable" in raw["cancellation_terms"]


async def test_comparison_does_not_just_pick_cheapest(core, event_id):
    await core.load_sample_quotes(event_id)
    cmp = await core.compare_quotes(event_id, "photography")
    names = {a.quote.quote_id: a.quote.vendor_name for a in cmp.assessments}
    assert names[cmp.cheapest_quote_id].startswith("Golden Hour")
    assert names[cmp.recommended_quote_id].startswith("Lumen")
    assert "cheaper" in cmp.explanation
    golden = next(a for a in cmp.assessments if a.quote.vendor_name.startswith("Golden"))
    assert any("Missing" in n for n in golden.notes)


async def test_sample_quotes_idempotent_and_simulated(core, event_id):
    first = await core.load_sample_quotes(event_id)
    again = await core.load_sample_quotes(event_id)
    assert first and again == []
    assert all(q.price_basis == PriceBasis.SIMULATED and q.status == QuoteStatus.SIMULATED for q in first)


def test_parse_text_without_llm_uses_regex():
    raw, mode = QuotationAgent(NullLLMProvider()).parse_text("$70 per guest, deposit $500")
    assert mode == "regex" and raw["per_guest_price"] == "70"
