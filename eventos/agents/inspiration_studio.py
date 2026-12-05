"""Inspiration Studio: Pinterest-style iterative visual discovery + persistent mood board.

Each discovery round is persisted. A saved image never changes the reference; a reference
never auto-saves results. "More like this" analyzes the reference image with the vision model
(downloaded temporarily, never re-hosted) and turns what it sees into the next search query.
"Different direction" keeps the core aesthetic but deliberately varies one dimension.
If vision is unavailable, queries fall back to provider tags and are labeled as such.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field

from eventos.agents.inspiration import clean_phrases
from eventos.database.repository import Repository
from eventos.integrations.image_search import ImageProviderError, ImageSearchProvider
from eventos.integrations.vision_provider import (
    ImageRef,
    VisionError,
    VisionProvider,
    load_image,
)
from eventos.models.event import EventBrief, InspirationProfile, InspirationSource
from eventos.models.inspiration_studio import (
    DiscoveryMode,
    DiscoveryRound,
    MoodBoard,
    SavedImage,
    StudioImage,
    StudioStyleProfile,
    VisualAttributes,
)

log = logging.getLogger("eventos.studio")

BATCH_SIZE = 10  # images per discovery round
MAX_FINISH_IMAGES = 8

REFERENCE_SYSTEM = (
    "You analyze one wedding/event inspiration photo to help find similar photos. Return JSON with keys: "
    "colors (dominant color names), flowers (flower types), decor_style (e.g. floral canopy, minimal decor, "
    "draping), lighting (short phrase), table_settings (list), venue (e.g. outdoor garden, ballroom, beach), "
    "architecture (e.g. mandap, arch, pergola), aesthetic (e.g. elegant, romantic, rustic, royal), "
    "mood (one short sentence). Every list item must be a 1-3 word phrase. Use [] when nothing applies; "
    "never write 'none'. Describe only what is visible."
)

COLLECTION_SYSTEM = (
    "You are a wedding designer analyzing a client's mood board as ONE collection. Return JSON with keys: "
    "theme (short name), overall_aesthetic (one sentence), color_palette (dominant first, then complementary), "
    "flowers, decor_elements, lighting (phrase), table_settings, stage_and_entrance, architecture, "
    "venue_preferences, common_patterns (what repeats across images), conflicts (images or elements that "
    "pull in different directions), recommendations (3-5 concrete design suggestions), uncertainties "
    "(what the images do not show clearly), confidence (0 to 1). List items are short phrases. Base every "
    "statement on the images; use [] when nothing applies. Keep each list to at most 5 items."
)

FILLER = {"find", "show", "me", "some", "inspiration", "inspirations", "ideas", "idea", "for", "my", "a", "an",
          "the", "i", "want", "would", "like", "please", "pictures", "photos", "images", "of", "with", "in",
          "studio", "browse", "explore", "looking", "get", "give", "help", "mood", "board", "to", "and", "something"}

VENUE_ALTERNATIVES = ["garden", "ballroom", "rooftop", "beach", "rustic barn", "palace courtyard", "lakeside"]
FLOWER_ALTERNATIVES = ["orchids", "wildflowers", "marigolds", "hydrangeas", "tulips", "dahlias", "ranunculus"]
PALETTE_SHIFT = {"blush": "terracotta", "pink": "lavender", "ivory": "champagne gold", "white": "emerald green",
                 "sage": "dusty blue", "green": "dusty blue", "gold": "silver", "red": "burgundy",
                 "peach": "coral", "lavender": "lilac", "blue": "navy", "cream": "mauve"}
DIRECTION_DIMENSIONS = ("decor", "venue", "palette", "flowers")


EVENT_WORDS = {"wedding", "reception", "party", "birthday", "gala", "event", "corporate", "conference"}


# "I have no idea what I want": one photo per distinct aesthetic, so the first round shows variety.
EXPLORE_STYLES: dict[str, list[tuple[str, str]]] = {
    "wedding": [("Traditional Indian", "indian wedding decoration"), ("Modern minimalist", "minimalist wedding table"),
                ("Luxury floral", "luxury wedding flowers decoration"), ("Garden", "garden wedding ceremony"),
                ("Royal", "royal wedding hall decoration"), ("Pastel", "pastel wedding decoration"),
                ("Contemporary", "modern wedding reception decor"), ("Rustic", "rustic wedding decoration"),
                ("Beach", "beach wedding"), ("Boho", "boho wedding decor"), ("Vintage", "vintage wedding table"),
                ("Classic white", "white wedding flowers decoration")],
    "birthday": [("Balloon party", "birthday balloons decoration"), ("Elegant dinner", "birthday dinner table"),
                 ("Boho", "boho party decoration"), ("Garden picnic", "garden party picnic"),
                 ("Neon glow", "neon party lights"), ("Pastel dessert table", "pastel party dessert table")],
    "corporate": [("Gala dinner", "gala dinner table"), ("Modern conference", "conference stage"),
                  ("Cocktail reception", "cocktail party event"), ("Garden reception", "outdoor event reception"),
                  ("Minimal branded", "minimal event decoration")],
}
EXPLORE_STYLES["conference"] = EXPLORE_STYLES["corporate"]
EXPLORE_STYLES["other"] = EXPLORE_STYLES["birthday"]

# Tags that say nothing about style (used to clean the tags-only fallback profile).
GENERIC_TAG_WORDS = {"wedding", "bride", "groom", "marriage", "couple", "love", "people", "man", "woman", "dress",
                     "gown", "model", "photography", "background", "wallpaper", "beautiful", "celebration",
                     "married", "romance", "romantic", "happy", "portrait", "nature", "lying", "modeling"}

REFINABLE = {"theme": "theme", "colors": "color_palette", "color": "color_palette", "palette": "color_palette",
             "flowers": "flowers", "decor": "decor_elements", "venue": "venue_preferences",
             "lighting": "lighting", "aesthetic": "overall_aesthetic", "tables": "table_settings"}


class StudioError(RuntimeError):
    """A user-facing Studio problem (nothing in the mood board is lost)."""


@dataclass
class StudioResult:
    board: MoodBoard
    round: DiscoveryRound | None = None
    focus: StudioImage | None = None  # image the user is looking at (detail view)
    message: str | None = None
    profile: StudioStyleProfile | None = None
    notes: list[str] = field(default_factory=list)


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-zA-Z][a-zA-Z\-']+", text.lower())]


# Words that describe the request or the logistics, not the look.
META_WORDS = FILLER | {"can", "you", "need", "some", "any", "our", "us", "we", "am", "is", "are", "be", "do",
                       "plan", "planning", "upcoming", "next", "year", "month", "day", "date", "budget", "guests",
                       "guest", "people", "dollars", "usd", "on", "at", "it", "this", "that", "inspo", "theme",
                       "themes", "looks", "look", "style", "vibes", "vibe", "pics", "pictures", "pinterest",
                       "moodboard", "build", "create", "make", "start", "new", "what", "how", "could", "should",
                       "about", "around", "really", "very", "love", "loves", "like", "want", "wants", "event",
                       "events", "ideas", "decor", "decoration", "decorations"}
MONTH_WORDS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
               "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
               "nov", "dec"}
EVENT_PHRASE = {"wedding": "wedding", "birthday": "birthday party", "corporate": "corporate event",
                "conference": "conference event", "other": "party"}
# Tags that mark a photo as an event scene rather than, say, a single flower close-up.
EVENT_VOCAB = {
    "wedding": {"wedding", "bride", "groom", "marriage", "ceremony", "reception", "decoration", "decor", "bouquet",
                "mandap", "couple", "celebration", "centerpiece", "venue", "arch", "altar", "banquet", "table",
                "married", "love", "romance", "engagement", "party", "event", "flowers"},
    "birthday": {"birthday", "party", "cake", "balloons", "celebration", "decoration", "candles", "table"},
    "corporate": {"event", "conference", "banquet", "gala", "stage", "decoration", "table", "hall"},
}
EVENT_VOCAB["conference"] = EVENT_VOCAB["corporate"]
EVENT_VOCAB["other"] = EVENT_VOCAB["birthday"] | EVENT_VOCAB["corporate"]

QUERY_LLM_SYSTEM = (
    "Turn an event-inspiration request into an image-library search query. Image libraries match words "
    "literally, so use 2-5 concrete visual words (culture, setting, decor, flowers, colors) plus the event word, "
    'e.g. "indian wedding decoration", "rustic barn wedding", "pastel garden wedding flowers". Never include '
    'dates, budgets, guest counts, city names or words like inspiration/ideas. If the request names its own '
    "style, setting or decor, use ONLY that; use the event context only when the request is generic "
    '(e.g. "inspiration for my wedding"). Return JSON: {"query": "..."}'
)


def _vocab_key(event_word: str) -> str:
    first = event_word.split()[0] if event_word else "wedding"
    return first if first in EVENT_VOCAB else "other"


def event_phrase(brief: EventBrief | None) -> str:
    return EVENT_PHRASE.get(brief.event_type.value if brief and brief.event_type else "wedding", "wedding")


def look_words(text: str, brief: EventBrief | None) -> list[str]:
    """The words in the request that describe the look (not logistics or filler)."""
    phrase = event_phrase(brief)
    location_words = set(_words(brief.location or "")) if brief else set()
    return [w for w in _words(text) if w not in META_WORDS and w not in MONTH_WORDS
            and w not in location_words and w not in set(phrase.split()) | EVENT_WORDS]


def _stem(w: str) -> str:
    return w[:-1] if w.endswith("s") and len(w) > 3 else w


def keeps_user_words(query: str, own: list[str]) -> bool:
    """An LLM rewrite must keep at least half of the user's own look words (e.g. 'beach')."""
    if not own:
        return True
    q = {_stem(w) for w in _words(query)}
    return sum(_stem(w) in q for w in own) * 2 >= len(own)


def initial_query(text: str, brief: EventBrief | None) -> str:
    """Deterministic request -> query: keep look words, drop logistics, anchor on the event."""
    phrase = event_phrase(brief)
    words = look_words(text, brief)
    if not words and brief:  # generic request ("inspiration for my wedding"): use the brief
        words += [w for w in _words(brief.theme or "") if w not in META_WORDS]
    words = list(dict.fromkeys(words))[:3]
    if not words and brief and brief.color_palette:
        words = _words(brief.color_palette[0])[:2]
    return " ".join(words + phrase.split() + (["decoration"] if len(words) < 2 else []))[:100]


def llm_query(llm, text: str, brief: EventBrief | None) -> str | None:
    """ASI:One LLM rewrite of the request into a short literal search query (None if unavailable)."""
    if llm is None or not getattr(llm, "available", False):
        return None
    context = ""
    if brief:
        context = (f" Event: {brief.event_type.value if brief.event_type else 'wedding'}; theme: {brief.theme or '-'};"
                   f" colors: {', '.join(brief.color_palette) or '-'}.")
    try:
        q = str(llm.complete_json(QUERY_LLM_SYSTEM, f"Request: {text}.{context}", max_tokens=300).get("query", ""))
    except Exception:  # noqa: BLE001 - any LLM failure falls back to the deterministic query
        return None
    words = _words(q)[:6]  # literal-match libraries do best with short queries
    if len(words) < 2 or any(w in MONTH_WORDS or w in {"budget", "guests", "inspiration"} for w in words):
        return None
    return " ".join(words)[:100]


def query_from_attributes(attrs: VisualAttributes, event_word: str = "wedding", limit: int = 5) -> str:
    """Compact, scene-anchored query: one color + one key element + the event word."""
    element = (attrs.architecture[:1] or attrs.decor_style[:1] or attrs.flowers[:1] or attrs.venue[:1])
    color = attrs.colors[:1]
    style = attrs.aesthetic[:1] if not color else []
    words = list(dict.fromkeys(_words(" ".join(style + color + element))))[: limit - 1]
    for w in event_word.split():
        if w not in words:
            words.append(w)
    return " ".join(words)[:100]


def vary(attrs: VisualAttributes, round_no: int) -> tuple[VisualAttributes, str]:
    """Different direction: keep the aesthetic, change one dimension (rotates each round)."""
    dim = DIRECTION_DIMENSIONS[round_no % len(DIRECTION_DIMENSIONS)]
    a = attrs.model_copy(deep=True)
    if dim == "decor":
        minimal = any("minimal" in d for d in a.decor_style)
        a.decor_style = ["lush floral"] if minimal else ["minimal modern"]
        change = f"decor: {'lush and floral' if minimal else 'more minimal'}"
    elif dim == "venue":
        current = " ".join(a.venue).lower()
        new = next((v for v in VENUE_ALTERNATIVES if v not in current), "ballroom")
        a.venue, a.architecture = [new], []
        change = f"venue: {new} instead of {', '.join(attrs.venue) or 'the current setting'}"
    elif dim == "palette":
        shifted = []
        for c in a.colors[:2] or ["ivory"]:
            key = next((k for k in PALETTE_SHIFT if k in c.lower()), None)
            shifted.append(PALETTE_SHIFT[key] if key else "jewel tone")
        a.colors = list(dict.fromkeys(shifted))
        change = f"colors: {', '.join(a.colors)} instead of {', '.join(attrs.colors[:2]) or 'the current palette'}"
    else:
        current = " ".join(a.flowers).lower()
        new = next((f for f in FLOWER_ALTERNATIVES if f not in current), "orchids")
        a.flowers = [new]
        change = f"flowers: {new} instead of {', '.join(attrs.flowers) or 'the current flowers'}"
    return a, change


def attributes_from_tags(image: StudioImage) -> VisualAttributes:
    return VisualAttributes(aesthetic=image.tags[:2], decor_style=image.tags[2:4], source="tags")


class InspirationStudio:
    def __init__(self, repo: Repository, provider: ImageSearchProvider | None, vision: VisionProvider,
                 agentverse_api_key: str | None = None, provider_error: str | None = None, llm=None):
        self.llm = llm
        self.repo = repo
        self.provider = provider
        self.vision = vision
        self.agentverse_api_key = agentverse_api_key
        self.provider_error = provider_error

    # ------------------------------------------------------------ helpers
    def _require_provider(self) -> ImageSearchProvider:
        if self.provider is None:
            raise StudioError(f"Image search is not configured: {self.provider_error or 'no provider'}. "
                              "Add PIXABAY_API_KEY to .env and restart the agent.")
        return self.provider

    def _seen_keys(self, event_id: str, board: MoodBoard) -> set[str]:
        seen = {i.key for i in board.selected_images}
        for r in self.repo.list_rounds(event_id)[-12:]:
            seen.update(i.key for i in r.results)
            if r.reference_image:
                seen.add(r.reference_image.key)
        return seen

    @staticmethod
    def _relevance(img: StudioImage, query_words: set[str], vocab: set[str]) -> int:
        tag_words = set(_words(" ".join(img.tags)))
        return 2 * len(tag_words & vocab) + len(tag_words & query_words)

    def _fetch_batch(self, query: str, seen: set[str], event_type: str = "wedding"
                     ) -> tuple[list[StudioImage], str, list[str]]:
        """Search, drop already-seen images, prefer event scenes, relax the query if nothing new comes back."""
        provider = self._require_provider()
        words = query.split()
        notes: list[str] = []
        tried = query
        while True:
            tried = " ".join(words)
            fresh: list[StudioImage] = []
            for page in (1, 2):
                try:
                    hits = provider.search(tried, page=page, per_page=15)
                except ImageProviderError as exc:
                    raise StudioError(f"{exc}. Your mood board is unchanged.") from exc
                fresh += [h for h in hits if h.key not in seen and h.key not in {f.key for f in fresh}]
                if len(fresh) >= BATCH_SIZE or len(hits) < 15:
                    break
            if fresh or len(words) <= 2:
                break
            # Drop the least important word but keep the event word ("wedding") at the end.
            words = words[:-2] + words[-1:] if words[-1] in EVENT_WORDS else words[:-1]
        if tried != query:
            notes.append(f"No new results for '{query}'; broadened to '{tried}'.")
        vocab = EVENT_VOCAB.get(event_type, EVENT_VOCAB["wedding"])
        qwords = set(tried.split())
        ranked = sorted(fresh, key=lambda i: self._relevance(i, qwords, vocab), reverse=True)  # stable
        return ranked[:BATCH_SIZE], tried, notes

    def _new_round(self, event_id: str, board: MoodBoard, mode: DiscoveryMode, query: str,
                   reference: StudioImage | None = None, attrs: VisualAttributes | None = None,
                   variation: str | None = None, notes: list[str] | None = None,
                   event_type: str = "wedding") -> StudioResult:
        results, used_query, more_notes = self._fetch_batch(query, self._seen_keys(event_id, board), event_type)
        notes = (notes or []) + more_notes
        if not results:
            raise StudioError(f"No images found for '{query}'. Try different words. Your mood board is unchanged.")
        last = self.repo.list_rounds(event_id)
        rnd = DiscoveryRound(event_id=event_id, round_no=(last[-1].round_no + 1) if last else 1, mode=mode,
                             query=used_query, provider=self.provider.name, reference_image=reference,
                             reference_attributes=attrs, variation=variation, results=results, notes=notes)
        self.repo.save_round(rnd)
        board.current_round_no = rnd.round_no
        board.current_reference_key = reference.key if reference else board.current_reference_key
        board.exploration_history.append({"round_no": rnd.round_no, "mode": mode.value, "query": used_query,
                                          "reference": reference.key if reference else None,
                                          "variation": variation})
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, round=rnd)  # notes live on the round

    def _find_image(self, event_id: str, key_or_id: str, board: MoodBoard) -> StudioImage:
        for img in board.selected_images:
            if key_or_id in (img.key, img.image_id):
                return img
        for r in reversed(self.repo.list_rounds(event_id)):
            for img in r.results + ([r.reference_image] if r.reference_image else []):
                if key_or_id in (img.key, img.image_id):
                    return img
        raise StudioError("I couldn't find that image any more. Open the latest results and try again.")

    def refresh(self, image: StudioImage) -> StudioImage:
        """Pixabay display URLs expire; re-fetch by id instead of reusing stale links."""
        if self.provider and image.provider == self.provider.name and self.provider.is_stale(image):
            try:
                fresh = self.provider.get(image.image_id)
            except ImageProviderError:
                return image
            if fresh:
                return image.model_copy(update={"preview_url": fresh.preview_url, "fetched_at": fresh.fetched_at})
        return image

    def _analyze_reference(self, image: StudioImage) -> tuple[VisualAttributes, list[str]]:
        if not self.vision.available:
            return attributes_from_tags(image), ["Vision model unavailable: used the image's tags (metadata only)."]
        try:
            data_url = load_image(ImageRef(self.refresh(image).preview_url), self.agentverse_api_key)
            data = self.vision.ask_json([data_url], REFERENCE_SYSTEM, "Analyze this inspiration photo.")
        except VisionError as exc:
            return attributes_from_tags(image), [f"Couldn't analyze the image ({exc}); used its tags instead."]
        attrs = VisualAttributes(
            colors=clean_phrases(data.get("colors") or []), flowers=clean_phrases(data.get("flowers") or []),
            decor_style=clean_phrases(data.get("decor_style") or []),
            lighting=data.get("lighting") if isinstance(data.get("lighting"), str) else None,
            table_settings=clean_phrases(data.get("table_settings") or []),
            venue=clean_phrases(data.get("venue") or []), architecture=clean_phrases(data.get("architecture") or []),
            aesthetic=clean_phrases(data.get("aesthetic") or []),
            mood=data.get("mood") if isinstance(data.get("mood"), str) else None, source="vision")
        if not any([attrs.colors, attrs.flowers, attrs.decor_style, attrs.venue, attrs.aesthetic]):
            return attributes_from_tags(image), ["The vision model found no event details; used the tags instead."]
        return attrs, []

    # ------------------------------------------------------------ actions
    def search(self, event_id: str, text: str, brief: EventBrief | None) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        rewritten = llm_query(self.llm, text, brief)
        own = list(dict.fromkeys(look_words(text, brief)))[:3]
        query = rewritten if rewritten and keeps_user_words(rewritten, own) else initial_query(text, brief)
        etype = brief.event_type.value if brief and brief.event_type else "wedding"
        return self._new_round(event_id, board, DiscoveryMode.SEARCH, query, event_type=etype)

    def more_like_this(self, event_id: str, image_key: str, event_word: str = "wedding") -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        ref = self._find_image(event_id, image_key, board)
        attrs, notes = self._analyze_reference(ref)
        query = query_from_attributes(attrs, event_word)
        return self._new_round(event_id, board, DiscoveryMode.MORE_LIKE_THIS, query, ref, attrs, notes=notes,
                               event_type=_vocab_key(event_word))

    def different_direction(self, event_id: str, image_key: str, event_word: str = "wedding") -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        ref = self._find_image(event_id, image_key, board)
        attrs, notes = self._analyze_reference(ref)
        varied, change = vary(attrs, len(board.exploration_history))
        query = query_from_attributes(varied, event_word)
        return self._new_round(event_id, board, DiscoveryMode.DIFFERENT_DIRECTION, query, ref, attrs,
                               variation=change, notes=notes, event_type=_vocab_key(event_word))

    def view(self, event_id: str, image_key: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        return StudioResult(board=board, focus=self.refresh(self._find_image(event_id, image_key, board)))

    def add(self, event_id: str, image_key: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        img = self._find_image(event_id, image_key, board)
        if board.has(img.key):
            return StudioResult(board=board, focus=img, message=f"Already in your mood board ({len(board.selected_images)} saved).")
        rnd = next((r for r in reversed(self.repo.list_rounds(event_id))
                    if any(i.key == img.key for i in r.results)), None)
        board.selected_images.append(SavedImage(**img.model_dump(), discovery_query=rnd.query if rnd else "",
                                                round_no=rnd.round_no if rnd else None))
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, focus=img, message=f"Saved to your mood board ({len(board.selected_images)} saved).")

    def remove(self, event_id: str, image_key: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        before = len(board.selected_images)
        board.selected_images = [i for i in board.selected_images if image_key not in (i.key, i.image_id)]
        if len(board.selected_images) == before:
            return StudioResult(board=board, message="That image wasn't in your mood board.")
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, message=f"Removed. {len(board.selected_images)} images in your mood board.")

    def go_to_round(self, event_id: str, round_no: int | None = None, offset: int = 0) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        rounds = self.repo.list_rounds(event_id)
        if not rounds:
            raise StudioError("No discovery rounds yet. Say `find inspiration <your style>` to start.")
        target = round_no if round_no is not None else (board.current_round_no or rounds[-1].round_no) + offset
        rnd = next((r for r in rounds if r.round_no == target), None)
        if rnd is None:
            raise StudioError(f"Round {target} doesn't exist (rounds 1-{rounds[-1].round_no}).")
        rnd = rnd.model_copy(update={"results": [self.refresh(i) for i in rnd.results]})
        board.current_round_no = rnd.round_no
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, round=rnd)

    def board(self, event_id: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        board = board.model_copy(update={"selected_images": [self.refresh(i) for i in board.selected_images]})
        return StudioResult(board=board)

    def explore(self, event_id: str, brief: EventBrief | None) -> StudioResult:
        """Diverse first round for users with no idea yet: one photo from each of 5 aesthetics."""
        provider = self._require_provider()
        board = self.repo.get_mood_board(event_id)
        etype = brief.event_type.value if brief and brief.event_type else "wedding"
        styles = EXPLORE_STYLES.get(etype, EXPLORE_STYLES["wedding"])
        done = sum(1 for h in board.exploration_history if h.get("mode") == "explore")
        start = (done * BATCH_SIZE) % len(styles)
        picked = [styles[(start + i) % len(styles)] for i in range(min(BATCH_SIZE, len(styles)))]
        seen = self._seen_keys(event_id, board)
        vocab = EVENT_VOCAB.get(etype, EVENT_VOCAB["wedding"])
        results, notes = [], []
        for label, query in picked:
            try:
                hits = provider.search(query, page=1, per_page=10)
            except ImageProviderError as exc:
                raise StudioError(f"{exc}. Your mood board is unchanged.") from exc
            fresh = [h for h in hits if h.key not in seen and h.key not in {r.key for r in results}]
            if not fresh:
                notes.append(f"No new photos for {label}.")
                continue
            best = max(fresh, key=lambda i: self._relevance(i, set(query.split()), vocab))
            results.append(best.model_copy(update={"label": label}))
        if not results:
            raise StudioError("I couldn't load inspiration photos right now. Your mood board is unchanged.")
        last = self.repo.list_rounds(event_id)
        rnd = DiscoveryRound(event_id=event_id, round_no=(last[-1].round_no + 1) if last else 1,
                             mode=DiscoveryMode.EXPLORE, query=" | ".join(label for label, _ in picked),
                             provider=provider.name, results=results, notes=notes)
        self.repo.save_round(rnd)
        board.current_round_no = rnd.round_no
        board.exploration_history.append({"round_no": rnd.round_no, "mode": "explore", "query": rnd.query,
                                          "reference": None, "variation": None})
        return StudioResult(board=self.repo.save_mood_board(board), round=rnd)

    def continue_browsing(self, event_id: str, brief: EventBrief | None) -> StudioResult:
        """Next batch for the current round's search (or the next set of aesthetics)."""
        board = self.repo.get_mood_board(event_id)
        rnd = self.repo.get_round(event_id, board.current_round_no) if board.current_round_no else None
        if rnd is None:
            return self.explore(event_id, brief)
        if rnd.mode == DiscoveryMode.EXPLORE:
            return self.explore(event_id, brief)
        etype = brief.event_type.value if brief and brief.event_type else "wedding"
        return self._new_round(event_id, board, DiscoveryMode.CONTINUE, rnd.query, rnd.reference_image,
                               rnd.reference_attributes, rnd.variation, event_type=etype)

    def refine(self, event_id: str, changes: dict[str, str]) -> StudioResult:
        """Apply the user's corrections to the style profile (requires re-confirmation)."""
        board = self.repo.get_mood_board(event_id)
        p = board.style_profile
        if p is None:
            raise StudioError("Finish your mood board first, then refine the style.")
        updates: dict = {}
        applied = []
        for key, value in changes.items():
            field_name = REFINABLE.get(key.strip().lower(), key if key in StudioStyleProfile.model_fields else None)
            if not field_name or not str(value).strip():
                continue
            if isinstance(getattr(p, field_name), list):
                updates[field_name] = [v.strip() for v in re.split(r",|\band\b", str(value)) if v.strip()]
            else:
                updates[field_name] = str(value).strip()
            applied.append(f"{key}: {value}")
        notes = str(changes.get("notes") or "").strip()
        if notes:
            llm_updates = self._llm_refine(p.model_copy(update=updates), notes)
            if llm_updates:
                updates.update(llm_updates)
                applied.append(f"note: {notes} (applied to {', '.join(llm_updates)})")
            else:
                applied.append(f"note: {notes}")
        if not applied:
            raise StudioError("Tell me what to change, e.g. `refine colors: emerald, gold`.")
        board.style_profile = p.model_copy(update={**updates, "confirmed": False,
                                                   "corrections": p.corrections + applied})
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, profile=board.style_profile, message="Updated: " + "; ".join(applied))

    def _llm_refine(self, p: StudioStyleProfile, note: str) -> dict:
        """Apply a free-text correction ("more pastel, add peonies") to the profile fields via the LLM."""
        if self.llm is None or not getattr(self.llm, "available", False):
            return {}
        allowed = ["theme", "overall_aesthetic", "color_palette", "flowers", "decor_elements", "lighting",
                   "venue_preferences", "table_settings", "stage_and_entrance"]
        current = p.model_dump(include=set(allowed))
        try:
            data = self.llm.complete_json(
                "You update a wedding style profile from the client's correction. Return JSON containing ONLY the "
                "fields that change, with their full new values (lists stay lists of short phrases). Keep "
                "everything the correction does not mention.",
                f"Current profile: {current}\nCorrection: {note}", max_tokens=600)
        except Exception:  # noqa: BLE001 - the note is still recorded
            return {}
        out = {}
        for k, v in data.items():
            if k not in allowed:
                continue
            if isinstance(current[k], list) and isinstance(v, list):
                out[k] = clean_phrases(v, max_words=6) or current[k]
            elif isinstance(v, str) and v.strip():
                out[k] = v.strip()
        return {k: v for k, v in out.items() if v != current[k]}

    def confirm(self, event_id: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        if board.style_profile is None:
            raise StudioError("Finish your mood board first so I can analyze it.")
        board.style_profile = board.style_profile.model_copy(update={"confirmed": True})
        board = self.repo.save_mood_board(board)
        return StudioResult(board=board, profile=board.style_profile)

    # ------------------------------------------------------------ finish
    def finish(self, event_id: str) -> StudioResult:
        board = self.repo.get_mood_board(event_id)
        if not board.selected_images:
            raise StudioError("Your mood board is empty. Open an image and tap **Add to mood board** first.")
        if board.style_profile and board.style_profile.board_signature == board.signature():
            return StudioResult(board=board, profile=board.style_profile,
                                notes=["Mood board unchanged since the last analysis; reused it."])
        images = board.selected_images[:MAX_FINISH_IMAGES]
        skipped = [i.key for i in board.selected_images[MAX_FINISH_IMAGES:]]
        loaded: list[tuple[SavedImage, str]] = []
        notes: list[str] = []
        if self.vision.available:
            for img in images:
                try:
                    loaded.append((img, load_image(ImageRef(self.refresh(img).preview_url), self.agentverse_api_key)))
                except VisionError as exc:
                    skipped.append(img.key)
                    notes.append(f"Couldn't load '{img.title()}' ({exc}).")
        profile = None
        if loaded:
            try:
                data = self.vision.ask_json([d for _, d in loaded], COLLECTION_SYSTEM,
                                            f"These {len(loaded)} images are the client's mood board.")
                profile = self._profile_from_json(data, [i.key for i, _ in loaded], skipped)
            except VisionError as exc:
                notes.append(f"Vision analysis failed ({exc}); built the profile from image tags only.")
        if profile is None:
            if not self.vision.available:
                notes.append("No vision model configured; profile built from image tags only.")
            profile = self._profile_from_tags(board.selected_images)
        profile.board_signature = board.signature()
        board.style_profile = profile
        board = self.repo.save_mood_board(board)
        if skipped and MAX_FINISH_IMAGES < len(board.selected_images):
            notes.append(f"Analyzed the first {MAX_FINISH_IMAGES} images.")
        return StudioResult(board=board, profile=profile, notes=notes)

    @staticmethod
    def _profile_from_json(data: dict, analyzed: list[str], skipped: list[str]) -> StudioStyleProfile:
        def lst(k):
            v = data.get(k) or []
            return clean_phrases(v if isinstance(v, list) else [v], max_words=8)

        def txt(k):
            return data.get(k) if isinstance(data.get(k), str) else None

        conf = data.get("confidence")
        return StudioStyleProfile(
            theme=txt("theme"), overall_aesthetic=txt("overall_aesthetic"), color_palette=lst("color_palette"),
            flowers=lst("flowers"), decor_elements=lst("decor_elements"), lighting=txt("lighting"),
            table_settings=lst("table_settings"), stage_and_entrance=lst("stage_and_entrance"),
            architecture=lst("architecture"), venue_preferences=lst("venue_preferences"),
            common_patterns=lst("common_patterns"), conflicts=lst("conflicts"),
            recommendations=[str(r) for r in (data.get("recommendations") or [])][:5],
            uncertainties=[str(u) for u in (data.get("uncertainties") or [])][:5],
            confidence=float(conf) if isinstance(conf, (int, float)) else None,
            analysis_mode="vision", analyzed_image_keys=analyzed, skipped_image_keys=skipped)

    @staticmethod
    def _profile_from_tags(images: list[SavedImage]) -> StudioStyleProfile:
        counts = Counter(t.lower() for i in images for t in i.tags
                         if not set(_words(t)) & GENERIC_TAG_WORDS)
        common = [t for t, _ in counts.most_common(8)]
        return StudioStyleProfile(theme=(" ".join(common[:2]).title() + " Style") if common else None,
                                  common_patterns=common,
                                  uncertainties=["Built from image tags only; the images were not visually analyzed."],
                                  analysis_mode="metadata_only", skipped_image_keys=[i.key for i in images])

    @staticmethod
    def to_inspiration_profile(event_id: str, p: StudioStyleProfile) -> InspirationProfile:
        """Hand the finished board to the rest of EventOS (vendor ranking, brief enrichment)."""
        style_words = clean_phrases(_words(" ".join(filter(None, [p.theme, p.overall_aesthetic]))))
        return InspirationProfile(
            event_id=event_id, source=InspirationSource.IMAGE,
            analysis_mode="vision_llm" if p.analysis_mode == "vision" else "rule_based",
            raw_input=f"Inspiration Studio mood board ({len(p.analyzed_image_keys)} images analyzed)",
            style_keywords=[w for w in style_words if len(w) > 3][:6], colors=p.color_palette[:6],
            decor_elements=p.decor_elements[:6], flowers=p.flowers[:6],
            venue_aesthetic=p.venue_preferences[:4], mood=p.overall_aesthetic,
            notes=[f"From Inspiration Studio ({p.analysis_mode})."])
