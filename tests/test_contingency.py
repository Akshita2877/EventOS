from datetime import date

from eventos.models.approval import ApprovalStatus
from eventos.models.booking import (
    BookingStatus,
    CancellationStatus,
    CompatibilityStatus,
)
from eventos.models.quotation import QuoteStatus

from .conftest import build_core


async def _booked_plan(db_url, event_id_fixture_core):
    core = event_id_fixture_core
    return core


async def test_caterer_cancellation_recovery_end_to_end(db_url, core, event_id):
    await core.load_sample_quotes(event_id)
    await core.plan(event_id)
    req = await core.request_booking(event_id, "catering")
    await core.decide(event_id, req.approval.approval_id, approve=True)

    # Two weeks before the wedding (2027-06-12), on the same shared database.
    later = build_core(db_url, today=date(2027, 5, 29))
    plan, approval = await later.simulate_cancellation(event_id, "catering")

    c = plan.cancellation
    assert c.simulated and c.days_before_event == 14 and c.vendor_name.startswith("Saffron")
    old = [b for b in later.repo.list_bookings(event_id) if b.vendor_id == c.vendor_id][0]
    assert old.status == BookingStatus.CANCELLED_BY_VENDOR
    names = {a.vendor.name: a for a in plan.candidates}
    assert "Saffron & Sage Catering (DEMO)" not in names
    assert names["Blossom Bites Catering (DEMO)"].status == CompatibilityStatus.CONFLICT  # delivery window + dietary
    assert names["Valley Feast Co. (DEMO)"].status == CompatibilityStatus.CONFLICT  # capacity
    assert plan.chosen and plan.chosen.status == CompatibilityStatus.COMPATIBLE
    assert plan.budget_before and plan.budget_after
    assert {"book_catering", "catering_quantity", "final_catering_quote"} <= {t.key for t in plan.affected_tasks}
    assert any(s.startswith("1. Received SIMULATED") for s in plan.steps)

    # Nothing changes until approval.
    assert later.repo.get_selections(event_id).get("catering") is None
    assert approval.status == ApprovalStatus.PENDING
    assert later.repo.get_cancellation(c.cancellation_id).status == CancellationStatus.PLAN_PROPOSED

    d = await later.decide(event_id, approval.approval_id, approve=True)
    assert d.applied
    assert later.repo.get_selections(event_id)["catering"] == plan.chosen.vendor.vendor_id
    assert later.repo.get_cancellation(c.cancellation_id).status == CancellationStatus.RESOLVED
    new_booking = later.repo.list_bookings(event_id, "catering")[-1]
    assert new_booking.vendor_id == plan.chosen.vendor.vendor_id
    assert new_booking.status == BookingStatus.PENDING_VENDOR_CONFIRMATION
    # old quote voided
    voided = [q for q in later.repo.list_quotes(event_id) if q.vendor_id == c.vendor_id]
    assert all(q.status == QuoteStatus.VOID for q in voided)


async def test_cancellation_without_vendor_is_rejected(core, event_id):
    import pytest

    from eventos.core.execution import UserInputError

    with pytest.raises(UserInputError):
        await core.simulate_cancellation(event_id, "catering")
