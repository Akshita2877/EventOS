"""Inspiration Studio: provider, discovery rounds, mood board state, vision, finish, Core hand-off."""

from __future__ import annotations

import hashlib

import httpx
import pytest

from eventos.core.execution import UserInputError
from eventos.integrations.image_search import (
    ImageProviderError,
    ImageRateLimited,
    ImageSearchProvider,
    OpenverseProvider,
    PixabayProvider,
)
from eventos.integrations.vision_provider import VisionError
from eventos.main_agent.message_handler import MessageHandler
from eventos.models.inspiration_studio import StudioImage

from .conftest import build_core

SENDER = "agent1qstudio"


# ------------------------------------------------------------------- fakes
class FakeImages(ImageSearchProvider):
    name = "pixabay"
    label = "Pixabay"

    def __init__(self, fail: Exception | None = None, empty_for: set[str] | None = None):
        super().__init__()
        self.queries: list[str] = []
        self.fail = fail
        self.empty_for = empty_for or set()

    def _img(self, query: str, n: int) -> StudioImage:
        iid = hashlib.md5(f"{query}-{n}".encode()).hexdigest()[:8]
        words = query.split()
        return StudioImage(image_id=iid, provider="pixabay", preview_url=f"https://img.test/{iid}.jpg",
                           source_url=f"https://pixabay.com/photos/{iid}/", tags=words[:3] + ["flowers"],
                           photographer="anna", license="Pixabay Content License")

    def search(self, query, page=1, per_page=15):
        if self.fail:
            raise self.fail
        self.queries.append(query)
        if query in self.empty_for:
            return []
        start = (page - 1) * per_page
        return [self._img(query, start + n) for n in range(per_page)]

    def get(self, image_id):
        return None


class FakeVision:
    name = "fake"

    def __init__(self, available=True, fail=False):
        self.available = available
        self.fail = fail
        self.calls: list[tuple[list[str], str]] = []

    def analyze_image(self, image):
        return {}

    def ask_json(self, images, system, instruction):
        self.calls.append((images, system))
        if self.fail:
            raise VisionError("model down")
        if "mood board" in system:
            return {"theme": "Modern Garden Wedding", "overall_aesthetic": "Elegant, minimal and romantic",
                    "color_palette": ["sage green", "ivory", "blush pink"], "flowers": ["peonies", "roses"],
                    "decor_elements": ["floral arch", "minimal tablescapes"], "lighting": "warm ambient",
                    "venue_preferences": ["outdoor garden"], "common_patterns": ["greenery"],
                    "conflicts": [], "recommendations": ["Use a floral arch for the ceremony"],
                    "uncertainties": ["guest count"], "confidence": 0.8}
        return {"colors": ["blush pink", "ivory"], "flowers": ["peonies"], "decor_style": ["floral canopy"],
                "lighting": "soft natural", "venue": ["outdoor garden"], "architecture": ["mandap"],
                "aesthetic": ["elegant"], "mood": "soft"}


@pytest.fixture
def studio_core(db_url, monkeypatch):
    import eventos.agents.inspiration_studio as st

    monkeypatch.setattr(st, "load_image", lambda ref, key=None: "data:image/jpeg;base64," + ref.uri[-12:])
    images, vision = FakeImages(), FakeVision()
    core = build_core(db_url, image_provider=images, vision=vision)
    core._fake = (images, vision)
    return core


def event(core, complete=True):
    from eventos.models.event import EventBrief

    if not complete:
        return core.repo.save_event(EventBrief()).event_id
    return core.create_event_from_dict({"event_type": "wedding", "location": "San Jose, California",
                                        "date": "2027-06-12", "guest_count": 150, "budget": 35000}).event_id


# --------------------------------------------------------------- providers
def test_pixabay_provider_params_cache_and_key_privacy():
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        p = request.url.params
        assert p["key"] == "SECRET"
        if "id" in p:
            return httpx.Response(200, json={"hits": [{"id": 7, "webformatURL": "https://pixabay.com/get/new_640.jpg",
                                                       "pageURL": "https://pixabay.com/photos/x-7/", "tags": "a"}]})
        assert p["q"] == "garden wedding" and p["per_page"] == "15"
        assert p["image_type"] == "photo" and p["safesearch"] == "true"
        return httpx.Response(200, json={"hits": [{"id": 7, "webformatURL": "https://pixabay.com/get/abc_640.jpg",
                                                   "pageURL": "https://pixabay.com/photos/x-7/",
                                                   "tags": "wedding, garden, flowers", "user": "anna", "user_id": 9}]})

    prov = PixabayProvider("SECRET", transport=httpx.MockTransport(handler))
    imgs = prov.search("garden wedding")
    assert imgs[0].tags == ["wedding", "garden", "flowers"]
    assert imgs[0].photographer_url == "https://pixabay.com/users/anna-9/"
    assert "SECRET" not in imgs[0].model_dump_json()
    prov.search("garden wedding")
    assert len(calls) == 1  # cached (Pixabay requires 24h caching)
    assert prov.get("7").preview_url.endswith("new_640.jpg")


def test_pixabay_rate_limit_and_errors():
    prov = PixabayProvider("k", transport=httpx.MockTransport(lambda r: httpx.Response(429, text="API rate limit exceeded")))
    with pytest.raises(ImageRateLimited):
        prov.search("x")
    prov = PixabayProvider("k", transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad key")))
    with pytest.raises(ImageProviderError, match="400"):
        prov.search("x")


def test_openverse_mapping():
    payload = {"results": [{"id": "u1", "url": "https://img/1.jpg", "foreign_landing_url": "https://flickr/1",
                            "creator": "bo", "license": "by", "license_version": "2.0",
                            "tags": [{"name": "wedding"}, {"name": "arch"}]}]}
    prov = OpenverseProvider(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
    img = prov.search("wedding")[0]
    assert img.provider == "openverse" and img.license == "CC BY 2.0" and img.tags == ["wedding", "arch"]


# --------------------------------------------------------------- discovery
async def test_search_returns_five_and_persists(studio_core):
    eid = event(studio_core)
    r = await studio_core.studio_action(eid, "search", text="find inspiration elegant indian garden wedding")
    assert len(r.round.results) == 5 and r.round.round_no == 1
    assert r.round.query == "elegant indian garden wedding"  # logistics and filler words dropped
    assert r.board.selected_images == []  # browsing never auto-saves
    assert studio_core.repo.get_round(eid, 1).query == r.round.query


async def test_add_dedupe_remove(studio_core):
    eid = event(studio_core)
    r = await studio_core.studio_action(eid, "search", text="garden wedding")
    first, second = r.round.results[0], r.round.results[1]
    await studio_core.studio_action(eid, "add", image=first.key)
    again = await studio_core.studio_action(eid, "add", image=first.key)
    assert len(again.board.selected_images) == 1 and "Already" in again.message
    await studio_core.studio_action(eid, "add", image=second.key)
    saved = studio_core.repo.get_mood_board(eid).selected_images
    assert [i.key for i in saved] == [first.key, second.key] and saved[0].discovery_query == "garden wedding decoration"
    await studio_core.studio_action(eid, "remove", image=first.key)
    assert [i.key for i in studio_core.repo.get_mood_board(eid).selected_images] == [second.key]


async def test_more_like_this_uses_vision_and_keeps_board(studio_core):
    images, vision = studio_core._fake
    eid = event(studio_core)
    r1 = await studio_core.studio_action(eid, "search", text="pastel wedding")
    pick = r1.round.results[2]
    await studio_core.studio_action(eid, "add", image=r1.round.results[0].key)
    r2 = await studio_core.studio_action(eid, "more", image=pick.key)
    images_sent, system = vision.calls[-1]
    assert images_sent[0].startswith("data:image/") and "similar photos" in system  # image really analyzed
    assert r2.round.mode.value == "more_like_this" and r2.round.reference_image.key == pick.key
    assert r2.round.reference_attributes.source == "vision"
    assert r2.round.query == "blush pink mandap wedding"  # one color + key element + event, short & literal
    assert not {i.key for i in r2.round.results} & {i.key for i in r1.round.results}  # no repeats
    assert len(r2.board.selected_images) == 1  # selections untouched
    # repeatable
    r3 = await studio_core.studio_action(eid, "more", image=r2.round.results[0].key)
    assert r3.round.round_no == 3


async def test_vision_failure_falls_back_to_tags_and_says_so(db_url, monkeypatch):
    import eventos.agents.inspiration_studio as st

    monkeypatch.setattr(st, "load_image", lambda ref, key=None: "data:image/jpeg;base64,x")
    core = build_core(db_url, image_provider=FakeImages(), vision=FakeVision(fail=True))
    eid = event(core)
    r1 = await core.studio_action(eid, "search", text="beach wedding decor")
    r2 = await core.studio_action(eid, "more", image=r1.round.results[0].key)
    assert r2.round.reference_attributes.source == "tags"
    assert any("used its tags" in n for n in r2.round.notes)


async def test_different_direction_varies_one_dimension(studio_core):
    eid = event(studio_core)
    r1 = await studio_core.studio_action(eid, "search", text="garden wedding")
    pick = r1.round.results[0].key
    more = await studio_core.studio_action(eid, "more", image=pick)
    diff = await studio_core.studio_action(eid, "direction", image=pick)
    assert diff.round.mode.value == "different_direction" and diff.round.variation
    assert diff.round.query != more.round.query
    assert "wedding" in diff.round.query


async def test_back_to_previous_round_and_restart_persistence(studio_core, db_url):
    eid = event(studio_core)
    r1 = await studio_core.studio_action(eid, "search", text="garden wedding")
    await studio_core.studio_action(eid, "add", image=r1.round.results[0].key)
    await studio_core.studio_action(eid, "more", image=r1.round.results[1].key)
    back = await studio_core.studio_action(eid, "round", offset=-1)
    assert back.round.round_no == 1 and [i.key for i in back.round.results] == [i.key for i in r1.round.results]
    # A fresh process (agent restart) sees the same board and rounds.
    restarted = build_core(db_url, image_provider=FakeImages(), vision=FakeVision())
    assert len(restarted.repo.get_mood_board(eid).selected_images) == 1
    assert len(restarted.repo.list_rounds(eid)) == 2


async def test_provider_failure_keeps_board(db_url, monkeypatch):
    images = FakeImages()
    core = build_core(db_url, image_provider=images, vision=FakeVision())
    eid = event(core)
    r1 = await core.studio_action(eid, "search", text="garden wedding")
    await core.studio_action(eid, "add", image=r1.round.results[0].key)
    images.fail = ImageRateLimited("Pixabay rate limit reached; try again in a minute")
    with pytest.raises(UserInputError, match="mood board is unchanged"):
        await core.studio_action(eid, "search", text="beach wedding")
    assert len(core.repo.get_mood_board(eid).selected_images) == 1


async def test_missing_provider_gives_config_error(db_url):
    core = build_core(db_url, vision=FakeVision(), image_provider_error="PIXABAY_API_KEY is not set")
    eid = event(core)
    with pytest.raises(UserInputError, match="PIXABAY_API_KEY"):
        await core.studio_action(eid, "search", text="garden wedding")


async def test_empty_results_broaden_query(db_url):
    images = FakeImages(empty_for={"rare velvet mandap wedding"})
    core = build_core(db_url, image_provider=images, vision=FakeVision())
    eid = event(core)
    r = await core.studio_action(eid, "search", text="rare velvet mandap wedding")
    assert r.round.query == "rare velvet wedding" and any("broadened" in n for n in r.round.notes)


# ------------------------------------------------------------------ finish
async def test_finish_analyzes_collection_and_runs_plan(studio_core):
    images, vision = studio_core._fake
    eid = event(studio_core)
    r = await studio_core.studio_action(eid, "search", text="garden wedding")
    for img in r.round.results[:3]:
        await studio_core.studio_action(eid, "add", image=img.key)
    result, plan = await studio_core.finish_mood_board(eid)
    sent, system = vision.calls[-1]
    assert len(sent) == 3 and "mood board" in system  # one call, whole collection
    p = result.profile
    assert p.analysis_mode == "vision" and len(p.analyzed_image_keys) == 3 and p.theme == "Modern Garden Wedding"
    assert studio_core.repo.get_mood_board(eid).style_profile.theme == "Modern Garden Wedding"
    insp = studio_core.repo.latest_inspiration(eid)
    assert insp.colors[:2] == ["sage green", "ivory"] and insp.vendor_hints["decor"]
    assert plan is not None and plan.budget.total_budget  # Core ran discovery, compatibility, budget, tasks
    calls_before = len(vision.calls)
    again, _ = await studio_core.finish_mood_board(eid)  # unchanged board: idempotent
    assert len(vision.calls) == calls_before and "reused" in again.notes[0]


async def test_finish_without_vision_is_labeled_metadata_only(db_url):
    core = build_core(db_url, image_provider=FakeImages(), vision=FakeVision(available=False))
    eid = event(core, complete=False)
    r = await core.studio_action(eid, "search", text="garden wedding")
    await core.studio_action(eid, "add", image=r.round.results[0].key)
    result, plan = await core.finish_mood_board(eid)
    assert result.profile.analysis_mode == "metadata_only" and result.profile.analyzed_image_keys == []
    assert plan is None  # brief incomplete: Core waits for event details


async def test_finish_empty_board(studio_core):
    eid = event(studio_core)
    with pytest.raises(UserInputError, match="empty"):
        await studio_core.finish_mood_board(eid)


# ------------------------------------------------------- conversation (ASI:One path)
async def test_text_commands_end_to_end(studio_core):
    h = MessageHandler(studio_core)
    r = await h.handle(SENDER, "find inspiration elegant indian garden wedding")
    assert "Inspiration Studio · round 1" in r.text and "1. **" in r.text and "Pixabay" in r.text
    eid = r.event_id
    await h.handle(SENDER, "add 2")
    r = await h.handle(SENDER, "more like 3")
    assert "round 2" in r.text and "seen by the vision model" in r.text
    await h.handle(SENDER, "add 1")
    r = await h.handle(SENDER, "view mood board")
    assert "2 images" in r.text
    r = await h.handle(SENDER, "remove 1")
    assert "1 image" in r.text
    r = await h.handle(SENDER, "back")
    assert "round 1" in r.text
    r = await h.handle(SENDER, "finish mood board")
    assert "Your wedding aesthetic: Modern Garden Wedding" in r.text
    assert "event details" in r.text  # draft event: asks for details before vendors
    assert len(studio_core.repo.get_mood_board(eid).selected_images) == 1


async def test_card_flow_end_to_end(studio_core):
    from uagents_core.contrib.protocols.chat.cards import (
        CarouselCardPayload,
        DetailCardPayload,
        validate_card_payload,
    )

    h = MessageHandler(studio_core, enable_cards=True)
    await h.handle(SENDER, "use sample event")
    r = await h.handle(SENDER, "show me wedding inspiration")
    carousel = next(c for c in r.cards if isinstance(c, CarouselCardPayload))
    assert len(carousel.items) == 5 and carousel.items[0].image.startswith("https://img.test/")
    open_sel = carousel.items[0].primary_cta.selection
    r = await h.handle(SENDER, "", selection=open_sel)  # Open
    detail = next(c for c in r.cards if isinstance(c, DetailCardPayload))
    labels = [c.label for c in detail.ctas]
    assert labels == ["Add to mood board", "More like this", "Different direction", "Back to results"]
    r = await h.handle(SENDER, "", selection=detail.ctas[0].selection)  # Add
    assert "Saved to your mood board (1 saved)" in r.text
    r = await h.handle(SENDER, "", selection=detail.ctas[1].selection)  # More like this
    assert "round 2" in r.text
    r = await h.handle(SENDER, "", selection={"action": "studio_finish"})
    assert "Your wedding aesthetic" in r.text and "Vendor shortlist" in r.text  # coordinated plan
    kinds = {"CarouselCardPayload": "carousel", "CustomCardPayload": "custom", "DetailCardPayload": "detail",
             "FormCardPayload": "form", "ReviewCardPayload": "review"}
    for card in r.cards:
        validate_card_payload(kinds[type(card).__name__], card.model_dump(exclude_none=True))


def test_request_to_query_drops_logistics_and_uses_brief():
    from eventos.agents.inspiration_studio import initial_query
    from eventos.models.event import EventBrief, EventType

    brief = EventBrief(event_type=EventType.WEDDING, location="San Jose, California", theme="romantic garden")
    assert initial_query("Can you give me some inspiration for my wedding?", brief) == "romantic garden wedding"
    assert initial_query("ideas for an indian wedding in San Jose in October for 200 guests", brief) == \
        "indian wedding decoration"
    assert initial_query("inspo for my party", EventBrief(event_type=EventType.BIRTHDAY)) == \
        "birthday party decoration"


def test_llm_query_used_and_validated():
    from eventos.agents.inspiration_studio import llm_query

    class LLM:
        available = True

        def __init__(self, q):
            self.q = q

        def complete_json(self, system, user, max_tokens=60):
            return {"query": self.q}

    assert llm_query(LLM("indian wedding marigold decoration"), "x", None) == "indian wedding marigold decoration"
    assert llm_query(LLM("wedding in october budget 60000"), "x", None) is None  # logistics rejected
    assert llm_query(LLM("x"), "x", None) is None  # too short


def test_results_ranked_by_event_relevance(db_url):
    from eventos.models.inspiration_studio import StudioImage

    class Mixed(FakeImages):
        def search(self, query, page=1, per_page=15):
            close_up = [StudioImage(image_id=f"f{n}", provider="pixabay", preview_url="u", source_url="s",
                                    tags=["marigold", "macro", "dew"]) for n in range(5)]
            scenes = [StudioImage(image_id=f"w{n}", provider="pixabay", preview_url="u", source_url="s",
                                  tags=["wedding", "decoration", "marigold"]) for n in range(3)]
            return (close_up + scenes) if page == 1 else []

    core = build_core(db_url, image_provider=Mixed(), vision=FakeVision())
    eid = event(core)
    import asyncio

    r = asyncio.run(core.studio_action(eid, "search", text="marigold wedding"))
    assert [i.image_id for i in r.round.results[:3]] == ["w0", "w1", "w2"]  # event scenes first


async def test_natural_requests_open_the_studio(studio_core):
    h = MessageHandler(studio_core)
    await h.handle(SENDER, "use sample event")
    for phrase in ["Can you give me some inspiration for my wedding?", "show me decor ideas",
                   "help me build a mood board", "show me pictures of wedding mandaps"]:
        r = await h.handle(SENDER, phrase)
        assert "Inspiration Studio · round" in r.text, phrase
    r = await h.handle(SENDER, "inspiration: soft pink peonies and candles")
    assert "Inspiration profile" in r.text  # typed description keeps the text-analysis path


def test_llm_rewrite_must_keep_users_own_style():
    from eventos.agents.inspiration_studio import keeps_user_words

    assert not keeps_user_words("indian garden wedding decoration blush pink", ["beach"])  # dropped "beach"
    assert keeps_user_words("marigold mandap wedding decoration", ["mandap", "marigolds"])  # plural ok
    assert keeps_user_words("blush pink gold indian garden wedding", [])  # generic request: anything goes
