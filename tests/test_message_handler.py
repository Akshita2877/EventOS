"""Conversation-level tests: the same path ASI:One messages take (minus the network)."""

from uuid import uuid4

from uagents_core.contrib.protocols.chat import (
    ChatMessage,
    MetadataContent,
    Resource,
    ResourceContent,
    StartSessionContent,
    TextContent,
)
from uagents_core.contrib.protocols.chat.cards import create_card_response_content

from eventos.main_agent.agent import build_reply, parse_incoming
from eventos.main_agent.message_handler import MessageHandler

SENDER = "agent1qtestuser"


async def test_conversation_flow(core):
    h = MessageHandler(core)
    r = await h.handle(SENDER, "I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000.")
    assert "Event brief created" in r.text and "event date" in r.text.lower()
    eid = r.event_id
    r = await h.handle(SENDER, "June 12, 2027. Colors are pastel pink, ivory and sage green; some guests are vegetarian")
    assert r.event_id == eid and "updated" in r.text.lower()
    assert core.repo.get_event(eid).is_complete()

    r = await h.handle(SENDER, "inspiration: soft romantic garden with peonies, garden roses and string lights")
    assert "peonies" in r.text
    r = await h.handle(SENDER, "find vendors")
    assert "DEMO DATA" in r.text and "Rosewood" in r.text
    r = await h.handle(SENDER, "check compatibility")
    assert "Detailed Enquiry Required" in r.text and "clear" in r.text
    r = await h.handle(SENDER, "load sample quotes")
    assert "SIMULATED" in r.text
    r = await h.handle(SENDER, "what's the budget?")
    assert "OVER BUDGET" in r.text
    r = await h.handle(SENDER, "compare catering quotes")
    assert "BEST VALUE" in r.text
    r = await h.handle(SENDER, "negotiate catering")
    assert "Approval needed" in r.text
    r = await h.handle(SENDER, "approve")
    assert "NOT sent" in r.text
    r = await h.handle(SENDER, "book catering")
    approval_id = core.repo.list_approvals(eid)[-1].approval_id
    r = await h.handle(SENDER, f"approve {approval_id}")
    assert "pending_vendor_confirmation" in r.text
    r = await h.handle(SENDER, "show tasks")
    assert "confirm_venue" in r.text
    r = await h.handle(SENDER, "simulate caterer cancellation")
    assert "SIMULATED cancellation" in r.text and "Recommended replacement" in r.text
    r = await h.handle(SENDER, "status")
    assert "Pending approvals" in r.text
    r = await h.handle(SENDER, "history")
    assert "vendor_discovery" in r.text


async def test_sessions_are_isolated(core):
    h = MessageHandler(core)
    await h.handle("alice", "use sample event")
    r = await h.handle("bob", "budget")
    assert "Welcome" in r.text


async def test_approve_requires_pending_and_never_crashes(core):
    h = MessageHandler(core)
    await h.handle(SENDER, "use sample event")
    r = await h.handle(SENDER, "approve")
    assert "no pending approvals" in r.text.lower()
    r = await h.handle(SENDER, "approve ZZZZ")
    assert "no pending" in r.text.lower() or "no approval" in r.text.lower()


async def test_card_selection_approves(core):
    h = MessageHandler(core, enable_cards=True)
    await h.handle(SENDER, "use sample event")
    await h.handle(SENDER, "find vendors")
    r = await h.handle(SENDER, "book venue")
    assert r.cards
    aid = r.cards[0].approve_cta.selection["approval_id"]
    r = await h.handle(SENDER, "", selection={"action": "approve", "approval_id": aid})
    assert "Approved" in r.text


def test_parse_incoming_text_card_and_image():
    msg = ChatMessage(content=[
        TextContent(type="text", text="hello"),
        create_card_response_content(selection={"action": "approve", "approval_id": "AB12"}),
        ResourceContent(resource_id=uuid4(), resource=Resource(uri="https://x/y.jpg", metadata={"mime_type": "image/jpeg"})),
    ])
    text, sel, images, started = parse_incoming(msg)
    assert text == "hello" and sel == {"action": "approve", "approval_id": "AB12"}
    assert [i.uri for i in images] == ["https://x/y.jpg"] and not started


def test_build_reply_shape():
    from eventos.main_agent.formatters import brief_card
    from eventos.models.event import EventBrief

    msg = build_reply("hi", [brief_card(EventBrief(guest_count=10))])
    kinds = [type(c).__name__ for c in msg.content]
    assert kinds == ["TextContent", "MetadataContent", "MetadataContent", "EndSessionContent"]
    assert msg.content[1].metadata == {"attachments": "true"}  # upload support announced on every reply
    assert "card_kind" in msg.content[2].metadata


async def test_next_step_buttons_and_form_card(core):
    from uagents_core.contrib.protocols.chat.cards import (
        CustomCardPayload,
        FormCardPayload,
        validate_card_payload,
    )

    h = MessageHandler(core, enable_cards=True)
    r = await h.handle(SENDER, "hi")
    assert any(isinstance(c, FormCardPayload) for c in r.cards)

    # Submitting the form creates the event exactly like typing it.
    form = {"action": "create_event", "event_type": "wedding", "location": "san jose", "date": "2027-06-12",
            "guests": 150, "budget": 35000, "theme": "romantic garden"}
    r = await h.handle(SENDER, "", selection=form)
    brief = core.repo.get_event(r.event_id)
    assert brief.is_complete() and brief.guest_count == 150 and brief.location == "San Jose, California"

    steps = [c for c in r.cards if isinstance(c, CustomCardPayload)]
    assert steps, "complete brief should offer Next steps buttons"
    button = steps[0].root.children[0].children[0]
    assert button.action.selection == {"action": "say", "text": "plan everything"}

    # Clicking a Next steps button behaves like typing the prompt.
    r = await h.handle(SENDER, "", selection=button.action.selection)
    assert "# Full plan" in r.text
    for card in r.cards:  # every card we emit passes the SDK's schema validation
        kind = {"CarouselCardPayload": "carousel", "DetailCardPayload": "detail", "FormCardPayload": "form",
                "ReviewCardPayload": "review", "CustomCardPayload": "custom"}[type(card).__name__]
        validate_card_payload(kind, card.model_dump(exclude_none=True))


async def test_partial_brief_form_asks_only_missing_fields(core):
    from uagents_core.contrib.protocols.chat.cards import FormCardPayload

    h = MessageHandler(core, enable_cards=True)
    r = await h.handle(SENDER, "a wedding in San Jose for 150 guests with a budget of $35,000")
    form = next(c for c in r.cards if isinstance(c, FormCardPayload))
    assert [f.name for f in form.fields] == ["date"]


async def test_cards_disabled_sends_none(core):
    h = MessageHandler(core, enable_cards=False)
    r = await h.handle(SENDER, "use sample event")
    assert r.cards == [] and r.suggestions  # suggestions still appear as "Next:" text


def test_card_click_sent_as_json_text():
    msg = ChatMessage(content=[TextContent(type="text", text='{"action": "say", "text": "budget"}')])
    text, sel, _, _ = parse_incoming(msg)
    assert text == "" and sel == {"action": "say", "text": "budget"}


async def test_vendor_carousels_select_and_compact_text(core):
    from uagents_core.contrib.protocols.chat.cards import CarouselCardPayload

    h = MessageHandler(core, enable_cards=True)
    await h.handle(SENDER, "use sample event")
    r = await h.handle(SENDER, "find vendors")
    carousels = [c for c in r.cards if isinstance(c, CarouselCardPayload)]
    assert [c.title for c in carousels] == ["Venue", "Catering", "Photography", "Decor & florals"]
    assert len(r.text.splitlines()) < 15 and "Excluded: Valley Feast" in r.text

    # Tap "Select" on a non-selected venue.
    item = next(i for i in carousels[0].items if i.primary_cta.label == "Select")
    r = await h.handle(SENDER, "", selection=item.primary_cta.selection)
    assert r.text.startswith(f"Selected **{item.title}**")
    eid = core.repo.get_session_event(SENDER)
    assert core.repo.get_selections(eid)["venue"] == item.id

    # Full plan stays short when cards carry the vendor list.
    r = await h.handle(SENDER, "plan everything")
    assert "Say `show tasks` for the list." in r.text
    assert len(r.text.splitlines()) < 60


# ------------------------------------------------------------------ inspiration images
class FakeVision:
    name = "fake"
    available = True

    def __init__(self, fail_on: set[str] | None = None):
        self.seen: list[str] = []
        self.fail_on = fail_on or set()

    def analyze_image(self, image):
        from eventos.integrations.vision_provider import VisionError

        self.seen.append(image)
        if image in self.fail_on:
            raise VisionError("unreadable")
        return {"style_keywords": ["romantic", "garden"], "colors": ["blush pink", "sage green"],
                "flowers": ["peonies"], "decor_elements": ["floral arch"], "venue_aesthetic": ["outdoor garden"],
                "mood": "soft and dreamy"}


async def test_photos_in_first_message_start_a_draft_event(db_url):
    from uagents_core.contrib.protocols.chat.cards import FormCardPayload

    from eventos.integrations.vision_provider import ImageRef

    from .conftest import build_core

    vision = FakeVision()
    core = build_core(db_url, vision=vision)
    h = MessageHandler(core, enable_cards=True)
    r = await h.handle(SENDER, "", images=[ImageRef("data:image/png;base64,AAA"), ImageRef("data:image/png;base64,BBB")])
    assert "Started a new event from your inspiration photos" in r.text and "peonies" in r.text
    assert len(vision.seen) == 2
    brief = core.repo.get_event(r.event_id)
    assert brief.color_palette == ["blush pink", "sage green"] and brief.theme == "romantic garden"
    assert "Added to your event brief" in r.text and "Now tell me about the event" in r.text
    form = next(c for c in r.cards if isinstance(c, FormCardPayload))
    assert {f.name for f in form.fields} == {"event_type", "location", "date", "guests", "budget"}
    # Event details afterwards complete the same event; the inspiration stays attached.
    r2 = await h.handle(SENDER, "a wedding in San Jose on 2027-06-12 for 150 guests with a budget of $35,000")
    assert r2.event_id == r.event_id and core.repo.get_event(r.event_id).is_complete()
    assert core.repo.latest_inspiration(r.event_id).analysis_mode == "vision_llm"


async def test_photo_with_event_details_and_partial_failure(db_url):
    from eventos.integrations.vision_provider import ImageRef

    from .conftest import build_core

    bad = "data:image/png;base64,BAD"
    core = build_core(db_url, vision=FakeVision(fail_on={bad}))
    h = MessageHandler(core)
    r = await h.handle(SENDER, "I love this look! garden wedding in San Jose on 2027-06-12 for 150 guests, budget $35k",
                       images=[ImageRef(bad), ImageRef("data:image/png;base64,OK")])
    assert core.repo.get_event(r.event_id).is_complete()
    assert "Could not read: image 1" in r.text and "peonies" in r.text


def test_image_refs_from_metadata_and_storage():
    from eventos.main_agent.agent import attachments_enabled_message

    rid = uuid4()
    msg = ChatMessage(content=[
        StartSessionContent(type="start-session"),
        ResourceContent(resource_id=uuid4(), resource=Resource(uri="opaque://x", metadata={
            "mime_type": "image/png", "url": "https://cdn.example.com/a.png"})),
        ResourceContent(resource_id=rid, resource=Resource(uri="agent-storage://agentverse.ai/v1/storage/abc",
                                                           metadata={"mime_type": "image/jpeg"})),
        ResourceContent(resource_id=uuid4(), resource=Resource(uri="https://x/doc.pdf", metadata={"mime_type": "application/pdf"})),
    ])
    _, _, images, started = parse_incoming(msg)
    assert started
    assert images[0].uri == "https://cdn.example.com/a.png"
    assert images[1].uri.startswith("agent-storage://") and images[1].resource_id == str(rid)
    assert len(images) == 2  # the PDF is ignored
    assert attachments_enabled_message().content[0].metadata == {"attachments": "true"}


def test_load_image_inlines_and_validates(monkeypatch):
    import httpx
    import pytest

    from eventos.integrations import vision_provider as vp

    assert vp.load_image(vp.ImageRef("data:image/png;base64,AAA")) == "data:image/png;base64,AAA"
    assert vp.load_image(vp.ImageRef("https://res.cloudinary.com/x/y.jpg")).startswith("https://res.cloudinary.com")

    def fake_get(url, **kw):
        if "big" in url:
            return httpx.Response(200, content=b"x" * (vp.MAX_IMAGE_BYTES + 1), headers={"content-type": "image/jpeg"})
        if "pin" in url:
            return httpx.Response(200, request=httpx.Request("GET", url), headers={"content-type": "text/html"},
                                  content=b'<head><meta property="og:image" content="https://i.example.com/p.png"></head>')
        if "html" in url:
            return httpx.Response(200, request=httpx.Request("GET", url), content=b"<html>",
                                  headers={"content-type": "text/html"})
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    monkeypatch.setattr(vp.httpx, "get", fake_get)
    assert vp.load_image(vp.ImageRef("https://cdn.example.com/a.png")) == "data:image/png;base64,iVBORw=="
    with pytest.raises(vp.VisionError, match="too large"):
        vp.load_image(vp.ImageRef("https://cdn.example.com/big.jpg"))
    with pytest.raises(vp.VisionError, match="no preview image"):
        vp.load_image(vp.ImageRef("https://cdn.example.com/html"))
    # A page link (e.g. a Pinterest pin) resolves to its og:image.
    assert vp.load_image(vp.ImageRef("https://www.pinterest.com/pin/123/")).startswith("data:image/png;base64,")
    with pytest.raises(vp.VisionError):
        vp.load_image(vp.ImageRef("agent-storage://x/y"))  # no resource id / key


def test_vision_output_cleaned_and_theme_only_from_known_styles():
    from eventos.agents.inspiration import clean_phrases, theme_from_styles

    assert clean_phrases(["None visible", "color palette", "Floral Arch", "floral arch",
                          "bare sandy ground with small pebbles and dry earth"]) == ["floral arch"]
    assert theme_from_styles(["color palette", "pastel", "romantic", "rustic"]) == "romantic rustic"
    assert theme_from_styles(["pastel", "earthy"]) is None


async def test_pasted_photo_link_and_mention_prefix(db_url):
    from .conftest import build_core

    vision = FakeVision()
    core = build_core(db_url, vision=vision)
    h = MessageHandler(core, enable_cards=True)

    import eventos.integrations.vision_provider as vp
    orig = vp.load_image
    vp.load_image = lambda ref, key=None: "data:image/png;base64,LINK"
    import eventos.agents.inspiration as insp
    insp.load_image = vp.load_image
    try:
        r = await h.handle(SENDER, "@agent1qtew4g9pd3are2yteefj8qjyf56qt6fnraewppdl77qfyyf29p40stytrv8 "
                                   "I love this look https://www.pinterest.com/pin/123/")
    finally:
        vp.load_image = orig
        insp.load_image = orig
    assert vision.seen == ["data:image/png;base64,LINK"]
    assert "Inspiration profile" in r.text and "@agent1" not in r.text


async def test_add_inspiration_photo_form(core):
    from uagents_core.contrib.protocols.chat.cards import FormCardPayload

    h = MessageHandler(core, enable_cards=True)
    await h.handle(SENDER, "use sample event")
    r = await h.handle(SENDER, "add inspiration photo")
    form = next(c for c in r.cards if isinstance(c, FormCardPayload))
    assert [f.name for f in form.fields] == ["image_url", "note"]
    assert form.submit_cta.selection == {"action": "add_inspiration"}
