from decimal import Decimal

import pytest

from eventos.agents.budget import BudgetAgent, allocate, estimate_price, quote_breakdown
from eventos.models.quotation import Quotation, QuoteStatus
from eventos.models.vendor import PriceBasis, VendorCategory


def q(**kw) -> Quotation:
    base = dict(event_id="e", vendor_id="v", vendor_name="V", category=VendorCategory.CATERING,
                status=QuoteStatus.SIMULATED, price_basis=PriceBasis.SIMULATED, source="test")
    base.update(kw)
    return Quotation(**base)


def test_allocation_sums_exactly():
    for total in (Decimal("35000"), Decimal("12345.67"), Decimal("999.99")):
        alloc = allocate(total)
        assert sum(alloc.values()) == total
    assert allocate(Decimal("35000"))["catering"] == Decimal("12250.00")


def test_bad_shares_rejected():
    with pytest.raises(ValueError):
        allocate(Decimal("100"), {"a": Decimal("0.5")})


def test_catering_quote_breakdown_is_reproducible():
    quote = q(per_guest_price=Decimal("72"), guest_count_basis=150, service_charge_rate=Decimal("0.20"),
              tax_rate=Decimal("0.0925"), delivery_charge=Decimal("250"), deposit_amount=Decimal("3000"))
    bd = quote_breakdown(quote, 150)
    assert bd.base == Decimal("10800.00")
    assert bd.service_charge == Decimal("2160.00")
    assert bd.tax == Decimal("1198.80")  # 9.25% of (10800 + 2160)
    assert bd.total == Decimal("14408.80")
    assert bd.balance_due == Decimal("14408.80")
    assert quote_breakdown(quote, 150) == bd


def test_guest_count_change_recalculates_and_notes():
    quote = q(per_guest_price=Decimal("72"), guest_count_basis=150, tax_rate=Decimal("0"))
    bd = quote_breakdown(quote, 180)
    assert bd.base == Decimal("12960.00")
    assert any("180" in a for a in bd.assumptions)


def test_missing_tax_flagged_not_invented():
    bd = quote_breakdown(q(base_price=Decimal("2900")), 150)
    assert bd.tax == Decimal("0.00")
    assert any("Tax not stated" in a for a in bd.assumptions)


def test_quote_without_price_raises():
    with pytest.raises(ValueError):
        quote_breakdown(q(), 150)


def test_estimates_use_price_level():
    assert estimate_price("catering", 100) == Decimal("7500.00")
    assert estimate_price("catering", 100, "PRICE_LEVEL_EXPENSIVE") == Decimal("10500.00")
    assert estimate_price("photography", 100) == Decimal("3500.00")


async def test_overspend_detected_for_demo_plan(core, event_id):
    await core.load_sample_quotes(event_id)
    report = await core.budget_report(event_id)
    assert report.over_budget is True
    assert report.planned_vendor_total > report.total_budget
    assert report.remaining < 0
    # Alternatives must be cheaper than the current plan and conflict-free.
    assert report.alternatives
    for alt in report.alternatives:
        assert alt.total < report.planned_vendor_total


def test_vendor_cost_labels_estimates(core):
    from eventos.models.event import EventBrief
    from eventos.models.vendor import DataSource, Vendor

    brief = EventBrief(guest_count=100, budget=Decimal("10000"))
    v = Vendor(event_id="e", name="Live Co", category=VendorCategory.CATERING, source=DataSource.GOOGLE_PLACES,
               external_id="x", price_estimate=Decimal("7500"), price_basis=PriceBasis.ESTIMATED)
    cost, label, *_ = BudgetAgent().vendor_cost(v, brief, None)
    assert cost == Decimal("7500.00") and "estimate" in label.lower()
