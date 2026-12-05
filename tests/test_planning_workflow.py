"""Inspiration-first planning journey: order of stages, requirements, brief confirmation, execution, changes."""

from __future__ import annotations

import pytest

from eventos.main_agent.message_handler import MessageHandler
from eventos.models.event import WorkflowStage

from .conftest import build_core
from .test_inspiration_studio import FakeImages, FakePlaces, FakeVision

SENDER = "agent1qjourney"


@pytest.fixture
def journey(db_url, monkeypatch):
    import eventos.agents.design_execution as de
    import eventos.agents.inspiration_studio as st

    monkeypatch.setattr(st, "load_image", lambda ref, key=None: "data:image/jpeg;base64,x")
    monkeypatch.setattr(de, "fetch_site_summary", lambda url, timeout_s=6.0: "garden wedding floral decor and design")
    core = build_core(db_url, image_provider=FakeImages(), vision=FakeVision(), places=FakePlaces())
    core.discovery.vendor_source = "google"
    return core, MessageHandler(core, enable_cards=True)


def stage(core, eid):
    return core.repo.get_event(eid).workflow_stage


async def _build_board(h, core):
    r = await h.handle(SENDER, "I'm planning a wedding, but I don't know what decor style I want.")
    eid = r.event_id
    assert stage(core, eid) == WorkflowStage.INSPIRATION_DISCOVERY
    first = core.repo.list_rounds(eid)[-1]
    r = await h.handle(SENDER, "", selection={"action": "studio_view", "image": first.results[1].key})  # 2nd image
    r = await h.handle(SENDER, "", selection={"action": "studio_more", "image": first.results[1].key})
    second = core.repo.list_rounds(eid)[-1]
    assert second.reference_image.key == first.results[1].key and len(second.results) == 10
    await h.handle(SENDER, "", selection={"action": "studio_add", "image": second.results[2].key})
    await h.handle(SENDER, "", selection={"action": "studio_more", "image": second.results[2].key})
    third = core.repo.list_rounds(eid)[-1]
    await h.handle(SENDER, "", selection={"action": "studio_add", "image": third.results[0].key})
    await h.handle(SENDER, "", selection={"action": "studio_direction", "image": third.results[0].key})
    assert stage(core, eid) == WorkflowStage.MOOD_BOARD_BUILDING
    return eid


async def test_full_journey_in_order(journey):
    core, h = journey
    eid = await _build_board(h, core)
    # Nothing about venue / ZIP / budget was asked during discovery.
    for rnd in core.repo.list_rounds(eid):
        assert rnd.mode.value in ("explore", "more_like_this", "different_direction")
    r = await h.handle(SENDER, "view mood board")
    assert "2 images" in r.text and stage(core, eid) == WorkflowStage.MOOD_BOARD_REVIEW
    r = await h.handle(SENDER, "", selection={"action": "studio_finish"})
    assert "Does this capture your style?" in r.text and stage(core, eid) == WorkflowStage.STYLE_ANALYSIS
    r = await h.handle(SENDER, "", selection={"action": "studio_confirm"})
    assert "Your inspiration board is ready" in r.text and stage(core, eid) == WorkflowStage.EVENT_REQUIREMENTS
    form = next(c for c in r.cards if type(c).__name__ == "FormCardPayload")
    names = [f.name for f in form.fields]
    assert "event_type" not in names  # already known from the first message ("planning a wedding")
    assert {"date", "location", "zip_code", "guests", "budget", "venue_type", "photo_video"} <= set(names)
    # Submit the requirements card.
    r = await h.handle(SENDER, "", selection={
        "action": "requirements_submit", "date": "2027-10-17", "location": "San Jose", "zip_code": "95112",
        "guests": 160, "budget": 55000, "venue_type": "Garden / outdoor estate", "indoor_outdoor": "outdoor",
        "venue_budget": 15000, "photo_video": "photography + videography", "dietary": "vegetarian",
        "approved": True})
    assert "Event brief" in r.text and stage(core, eid) == WorkflowStage.EVENT_BRIEF_CONFIRMATION
    brief = core.repo.get_event(eid)
    assert brief.zip_code == "95112" and brief.guest_count == 160 and brief.photo_video.endswith("videography")
    assert brief.location == "San Jose, California"
    # Confirm the brief -> multi-agent execution -> final plan
    r = await h.handle(SENDER, "confirm")
    assert stage(core, eid) == WorkflowStage.FINAL_PLAN
    for section in ("1. Event overview", "2. Mood board & design concept", "3. Palette & decoration",
                    "4. Recommended venues", "5. Recommended vendors", "6. Compatibility", "7. Budget breakdown",
                    "8. Timeline", "9. Vendor inquiries", "10. Next steps"):
        assert section in r.text, section
    assert "Videography" in r.text and "Design: Flowers" in r.text  # combined budget across services
    modules = {(x.module, x.action) for x in core.history(eid)}
    assert {("vendor_discovery", "discover"), ("vendor_discovery", "discover_design"), ("compatibility", "evaluate"),
            ("budget", "build_report"), ("coordination", "generate_and_report")} <= modules
    approval = next(a for a in core.repo.list_approvals(eid) if a.status.value == "pending")
    assert approval.action.value == "send_inquiries" and len(approval.payload["negotiation_ids"]) >= 8
    # Repeat confirmation: no duplicate agent execution.
    runs_before = len(core.history(eid))
    r = await h.handle(SENDER, "", selection={"action": "brief_confirm"})
    assert "already planned" in r.text and len(core.history(eid)) == runs_before


async def test_finish_needs_a_saved_image(journey):
    core, h = journey
    await h.handle(SENDER, "I'm planning a wedding, but I don't know what decor style I want.")
    r = await h.handle(SENDER, "finish mood board")
    assert "empty" in r.text.lower()


async def test_typed_requirements_and_follow_up(journey):
    core, h = journey
    eid = await _build_board(h, core)
    await h.handle(SENDER, "finish mood board")
    await h.handle(SENDER, "looks good")
    r = await h.handle(SENDER, "It's on June 12, 2027 in San Jose 95112")
    assert stage(core, eid) == WorkflowStage.EVENT_REQUIREMENTS and "guest" in r.text.lower()
    r = await h.handle(SENDER, "150 guests and a budget of $45,000")
    assert stage(core, eid) == WorkflowStage.EVENT_BRIEF_CONFIRMATION and "Event brief" in r.text
    assert core.repo.get_event(eid).zip_code == "95112"


async def test_modifications_after_plan(journey):
    core, h = journey
    eid = await _build_board(h, core)
    await h.handle(SENDER, "finish mood board")
    await h.handle(SENDER, "looks good")
    await h.handle(SENDER, "June 12, 2027 in San Jose, 150 guests, budget $45,000")
    await h.handle(SENDER, "confirm")
    r = await h.handle(SENDER, "find cheaper decorators")
    assert "Lower-cost decorator options" in r.text and stage(core, eid) == WorkflowStage.PLAN_MODIFICATION
    before = core.repo.get_selections(eid).get("photography")
    r = await h.handle(SENDER, "find a different photographer")
    assert "Switched photography" in r.text and core.repo.get_selections(eid)["photography"] != before
    r = await h.handle(SENDER, "increase the guest count to 180")
    assert "Updated guest count" in r.text and core.repo.get_event(eid).guest_count == 180
    assert "Design: Furniture & rentals (180 guests)" in r.text  # combined budget, re-estimated for 180
    r = await h.handle(SENDER, "find more venues")
    assert "Searched again with focus" in r.text
    r = await h.handle(SENDER, "change the color palette to emerald and gold")
    assert "Palette updated" in r.text
    assert core.repo.get_mood_board(eid).style_profile.color_palette == ["emerald", "gold"]
    pending = [a for a in core.repo.list_approvals(eid) if a.status.value == "pending"]
    assert len(pending) == 1 and len(pending[0].payload["negotiation_ids"]) >= 8  # all inquiries rebuilt


async def test_new_chat_starts_new_event_but_follow_ups_continue(journey):
    core, h = journey
    r1 = await h.handle(SENDER, "I'm planning a wedding, but I don't know what decor style I want.", session="chat-1")
    r2 = await h.handle(SENDER, "add 1", session="chat-1")
    assert r2.event_id == r1.event_id
    r3 = await h.handle(SENDER, "I'm planning a birthday party and have no idea what theme I want", session="chat-2")
    assert r3.event_id != r1.event_id  # new chat that starts planning -> fresh event
    r4 = await h.handle(SENDER, "add 2", session="chat-3")  # unknown session, not a new journey -> continue latest
    assert r4.event_id == r3.event_id
    r5 = await h.handle(SENDER, "view mood board", session="chat-1")  # old chat keeps its own event
    assert r5.event_id == r1.event_id


async def test_combined_budget_is_deterministic(journey):
    core, h = journey
    eid = await _build_board(h, core)
    await h.handle(SENDER, "finish mood board")
    await h.handle(SENDER, "looks good")
    await h.handle(SENDER, "June 12, 2027 in San Jose, 150 guests, budget $45,000")
    plan = await core.workflow.confirm_brief(eid)
    assert plan.budget.total == sum((x.amount for x in plan.budget.lines))
    assert plan.budget.remaining == plan.budget.budget - plan.budget.total


def test_dedupe_never_empties_a_category():
    from eventos.agents.design_execution import dedupe_across_categories
    from eventos.models.vendor import DataSource, Vendor, VendorCategory

    shared = Vendor(event_id="e", name="Party Rentals Co", category=VendorCategory.LIGHTING,
                    source=DataSource.GOOGLE_PLACES, external_id="p1")
    out = dedupe_across_categories({"lighting": [shared],
                                    "rentals": [shared.model_copy(update={"category": VendorCategory.RENTALS})]})
    assert out["lighting"][0].also_offers == ["Furniture & rentals"] and len(out["rentals"]) == 1


def test_style_tier_ignores_vague_words():
    from eventos.agents.design_execution import style_tier
    from eventos.models.inspiration_studio import StudioStyleProfile

    assert style_tier(StudioStyleProfile(overall_aesthetic="vast, clean grandeur with intimate rituals")) == "standard"
    assert style_tier(StudioStyleProfile(theme="Minimalist Modern Wedding")) == "minimal"
    assert style_tier(StudioStyleProfile(theme="Royal Palace Wedding")) == "luxe"


def test_continue_browsing_phrases():
    for t in ["continue browsing", "continue", "more", "keep going", "continue exploring", "show me more",
              "next", "more images please", "load more"]:
        assert MessageHandler._studio_command(t)[0] == "continue", t
