from decimal import Decimal

import pytest

from eventos.core.execution import StepFailed, UserInputError, run_step
from eventos.models.approval import ApprovalStatus
from eventos.models.booking import BookingStatus, RunStatus
from eventos.models.event import EventStatus
from eventos.models.quotation import QuoteStatus


async def test_full_plan_uses_shared_state(core, event_id):
    plan = await core.plan(event_id)
    assert set(plan.discovery.selections) == {"venue", "catering", "photography", "decor"}
    assert plan.compatibility.results
    assert plan.budget.total_budget == Decimal("35000.00")
    assert len(plan.tasks.tasks) == 11
    ctx = core._ctx(event_id)
    # every module wrote to the same event record
    assert ctx.selections and ctx.tasks and ctx.compatibility
    assert core.repo.latest_budget_snapshot(event_id)
    modules = {r.module for r in core.history(event_id)}
    assert {"vendor_discovery", "compatibility", "budget", "coordination"} <= modules
    assert ctx.brief.status == EventStatus.VENDORS_SHORTLISTED


async def test_compatibility_auto_runs_discovery(core, event_id):
    out = await core.evaluate_compatibility(event_id)
    assert out.prerequisites_run == ["vendor discovery"]


async def test_incomplete_event_blocks_discovery(core):
    r = await core.understand("a wedding in San Jose for 100 guests")
    with pytest.raises(UserInputError, match="date"):
        await core.discover_vendors(r.brief.event_id)


async def test_booking_requires_approval_and_is_never_confirmed(core, event_id):
    await core.plan(event_id)
    req = await core.request_booking(event_id, "venue")
    assert core.repo.list_bookings(event_id) == []  # nothing happens before approval
    d = await core.decide(event_id, req.approval.approval_id, approve=True)
    assert d.applied
    bookings = core.repo.list_bookings(event_id)
    assert len(bookings) == 1 and bookings[0].status == BookingStatus.PENDING_VENDOR_CONFIRMATION
    with pytest.raises(UserInputError, match="already"):
        await core.decide(event_id, req.approval.approval_id, approve=True)  # idempotent
    assert len(core.repo.list_bookings(event_id)) == 1
    task = core.repo.get_task_by_key(event_id, "confirm_venue")
    assert task.status.value == "in_progress"


async def test_reject_changes_nothing(core, event_id):
    await core.plan(event_id)
    req = await core.request_booking(event_id, "catering")
    d = await core.decide(event_id, req.approval.approval_id, approve=False)
    assert not d.applied and d.approval.status == ApprovalStatus.REJECTED
    assert core.repo.list_bookings(event_id) == []


async def test_booking_refused_on_conflict(core, event_id):
    await core.plan(event_id)
    await core.select_vendor(event_id, "Gilded Arch")  # needs 8h setup; venue allows 6h
    with pytest.raises(UserInputError, match="won't request"):
        await core.request_booking(event_id, "decor")


async def test_new_approval_supersedes_old(core, event_id):
    await core.plan(event_id)
    a1 = (await core.request_booking(event_id, "venue")).approval
    a2 = (await core.request_booking(event_id, "venue")).approval
    assert core.repo.get_approval(a1.approval_id).status == ApprovalStatus.SUPERSEDED
    assert core.repo.get_approval(a2.approval_id).status == ApprovalStatus.PENDING


async def test_negotiation_simulated_never_claims_sent(core, event_id):
    await core.load_sample_quotes(event_id)
    await core.plan(event_id)
    out = await core.negotiate(event_id, "catering")
    assert out.negotiation.target_price <= Decimal("14408.80")
    d = await core.decide(event_id, out.approval.approval_id, approve=True)
    text = " ".join(d.messages)
    assert "NOT sent" in text and "SIMULATED" in text
    neg = core.repo.get_negotiation(out.negotiation.negotiation_id)
    assert neg.status.value == "counter_received" and neg.simulated_reply.startswith("[SIMULATED")
    ctx = core._ctx(event_id)
    active = ctx.active_quote(ctx.selected_vendor("catering").vendor_id)
    assert active.status == QuoteStatus.COUNTER_OFFER
    report = await core.budget_report(event_id)
    line = next(line for line in report.lines if line.category == "catering")
    assert line.basis == "simulated counter-offer" and line.total < Decimal("14408.80")


async def test_run_step_records_failure_and_retries(core, event_id):
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise RuntimeError("integration down")

    with pytest.raises(StepFailed):
        await run_step(core.repo, "test", "boom", event_id, boom, retries=2, backoff_s=0)
    assert calls["n"] == 3
    run = core.history(event_id)[-1]
    assert run.status == RunStatus.FAILED and run.attempts == 3 and "integration down" in run.error


async def test_run_step_timeout(core, event_id):
    import asyncio

    async def slow():
        await asyncio.sleep(1)

    with pytest.raises(StepFailed, match="timed out"):
        await run_step(core.repo, "test", "slow", event_id, slow, timeout_s=0.05)
