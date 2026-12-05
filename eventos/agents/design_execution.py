"""Design execution: turn a confirmed mood-board style profile into vendors, checks and costs.

* Style matching uses only real evidence: the provider's description (Google editorial summary)
  and the vendor website's own title/description. No evidence => no style claim.
* Compatibility rules for the design scope (installations, open flame, florist/decorator overlap,
  lighting and rentals needs, setup time, teardown).
* Decor cost estimate: deterministic benchmark arithmetic, labeled as an estimate (never a quote).
"""

from __future__ import annotations

import html
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal

import httpx

from eventos.agents.budget import fmt_usd, money
from eventos.models.booking import CompatibilityResult
from eventos.models.booking import CompatibilityStatus as S
from eventos.models.event import EventBrief
from eventos.models.inspiration_studio import StudioStyleProfile
from eventos.models.vendor import DataSource, Vendor

log = logging.getLogger("eventos.design")

DESIGN_CATEGORIES: tuple[str, ...] = ("decorator", "decor", "planner", "lighting", "rentals")
DESIGN_LABELS = {"decorator": "Decorators & event design", "decor": "Florists", "planner": "Wedding planners",
                 "lighting": "Lighting specialists", "rentals": "Furniture & rentals"}
# What each category is expected to cover (used for evidence of relevant services).
SERVICE_WORDS = {
    "decorator": {"decor", "decoration", "decorations", "design", "styling", "mandap", "stage", "backdrop", "event"},
    "decor": {"florist", "floral", "flowers", "bouquet", "bouquets", "centerpieces", "arrangements"},
    "planner": {"planner", "planners", "planning", "coordination", "coordinator", "coordinators"},
    "lighting": {"lighting", "lights", "uplighting", "chandelier", "led", "production", "audio"},
    "rentals": {"rentals", "rental", "furniture", "chairs", "tables", "linens", "tent", "party"},
}
STOP = {"with", "and", "the", "for", "wedding", "event", "style", "soft", "elegant", "touches", "accents", "warm"}

LUXE_WORDS = {"luxury", "luxurious", "royal", "opulent", "grand", "lavish", "glam", "glamorous", "palace", "regal"}
MINIMAL_WORDS = {"minimal", "minimalist", "simple", "understated", "pared-back", "sparse"}
TIER_MULTIPLIER = {"minimal": Decimal("0.65"), "standard": Decimal("1.0"), "luxe": Decimal("1.9")}
INSTALLATION_WORDS = ("hanging", "installation", "canopy", "chandelier", "suspended", "overhead", "ceiling", "arch")
FLAME_WORDS = ("candle", "candles", "lantern", "lanterns", "diya", "diyas", "fire", "torch")
LIGHTING_WORDS = ("string light", "fairy light", "uplight", "chandelier", "lantern", "spotlight", "lighting", "lights")
RENTAL_WORDS = ("lounge", "furniture", "chair", "sofa", "linen", "charger", "tableware", "drape", "draping", "tent")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z\-']+", text.lower())


def profile_text(p: StudioStyleProfile) -> str:
    return " ".join([p.theme or "", p.overall_aesthetic or "", p.lighting or "", *p.color_palette, *p.flowers,
                     *p.decor_elements, *p.venue_preferences, *p.table_settings, *p.stage_and_entrance,
                     *p.architecture]).lower()


def style_terms(p: StudioStyleProfile) -> set[str]:
    return {w for w in _words(profile_text(p)) if len(w) > 3 and w not in STOP}


def style_tier(p: StudioStyleProfile) -> str:
    words = set(_words(profile_text(p)))
    if words & LUXE_WORDS:
        return "luxe"
    if words & MINIMAL_WORDS:
        return "minimal"
    return "standard"


# ------------------------------------------------------------------ evidence
def fetch_site_summary(url: str, timeout_s: float = 6.0) -> str | None:
    """Vendor website title + meta description (its own words). None if unreachable."""
    try:
        r = httpx.get(url, timeout=timeout_s, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (compatible; EventOS/0.1)"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
        return None
    page = r.text[:200_000]
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
    desc = (re.search(r'<meta[^>]+name=["\']description["\'][^>]*content=["\']([^"\']+)', page, re.I)
            or re.search(r'<meta[^>]+property=["\']og:description["\'][^>]*content=["\']([^"\']+)', page, re.I))
    parts = [html.unescape(m.group(1)).strip() for m in (title, desc) if m]
    text = " | ".join(re.sub(r"\s+", " ", x) for x in parts if x)
    return text[:400] or None


def collect_evidence(vendors: list[Vendor], fetch=None, max_workers: int = 6) -> dict[str, list[tuple[str, str]]]:
    """vendor_id -> [(source label, text)] from description and website (fetched concurrently)."""
    fetch = fetch or fetch_site_summary
    out: dict[str, list[tuple[str, str]]] = {v.vendor_id: [] for v in vendors}
    for v in vendors:
        if v.description:
            out[v.vendor_id].append(("Google listing summary", v.description))
        if v.source == DataSource.DEMO and v.tags:
            out[v.vendor_id].append(("Demo data tags (simulated)", ", ".join(v.tags)))
    live = [v for v in vendors if v.website]
    if live:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for v, summary in zip(live, pool.map(lambda x: fetch(x.website), live), strict=True):
                if summary:
                    out[v.vendor_id].append((f"Website ({v.website})", summary))
    return out


def score_style(vendor: Vendor, evidence: list[tuple[str, str]], terms: set[str]) -> Vendor:
    """Evidence-backed style match. Only words actually found in the vendor's own text count."""
    text = " ".join(t for _, t in evidence).lower()
    words = set(_words(text))
    style_hits = sorted(terms & words)
    service_hits = sorted(SERVICE_WORDS.get(vendor.category.value, set()) & words)
    lines = []
    for label, t in evidence:
        found = [w for w in style_hits + service_hits if w in t.lower()]
        if found:
            lines.append(f"{label}: \"{t[:140]}\" (matches: {', '.join(dict.fromkeys(found))})")
    if not lines:
        lines = ["No style evidence found (listing only); ask for a portfolio."]
    score = min(len(style_hits), 5) * 12 + min(len(service_hits), 3) * 8
    score += (vendor.rating or 0) * 4 + min(math.log10((vendor.rating_count or 0) + 1), 3) * 3
    return vendor.model_copy(update={"style_score": round(score, 1), "style_evidence": lines})


def dedupe_across_categories(by_cat: dict[str, list[Vendor]]) -> dict[str, list[Vendor]]:
    """A business found in several categories is listed once (first category), with 'also offers'."""
    seen: dict[str, tuple[str, int]] = {}
    out: dict[str, list[Vendor]] = {c: [] for c in by_cat}
    for cat in DESIGN_CATEGORIES:
        for v in by_cat.get(cat, []):
            key = v.external_id
            if key in seen:
                first_cat, idx = seen[key]
                prev = out[first_cat][idx]
                out[first_cat][idx] = prev.model_copy(update={"also_offers": list(dict.fromkeys(
                    prev.also_offers + [DESIGN_LABELS[cat]]))})
                continue
            seen[key] = (cat, len(out[cat]))
            out[cat].append(v)
    # Never leave a category empty because of de-duplication: show the shared business there too.
    for cat, vs in by_cat.items():
        if vs and not out.get(cat):
            out[cat] = list(vs)
    return out


# ------------------------------------------------------------- compatibility
def evaluate_design(brief: EventBrief, profile: StudioStyleProfile, venue: Vendor | None,
                    picks: dict[str, Vendor]) -> list[CompatibilityResult]:
    text = profile_text(profile)
    results: list[CompatibilityResult] = []

    def add(rule, vendors, status, explanation, evidence, follow_up=None):
        vendors = [v for v in vendors if v is not None]
        results.append(CompatibilityResult(event_id=brief.event_id, rule=rule, vendor_ids=[v.vendor_id for v in vendors],
                                           vendor_names=[v.name for v in vendors], status=status,
                                           explanation=explanation, evidence=evidence, follow_up=follow_up))

    def venue_policy(field_name: str):
        return getattr(venue.policies, field_name) if venue else None

    installs = [w for w in INSTALLATION_WORDS if w in text]
    if installs:
        allowed = venue_policy("allows_hanging_installations")
        what = f"Mood board includes {', '.join(installs)} installations"
        if venue is None:
            add("venue_installations", [], S.NEEDS_VERIFICATION, f"{what}; no venue chosen yet.",
                "Style profile.", "Choose a venue, then confirm rigging/installation rules.")
        elif allowed is None:
            add("venue_installations", [venue], S.NEEDS_VERIFICATION, f"{what}; venue rules unknown.",
                f"{venue.name}: `allows_hanging_installations` not recorded.", "Ask the venue about rigging points and installation rules.")
        elif allowed:
            add("venue_installations", [venue], S.COMPATIBLE, f"{what}; the venue allows them.",
                f"{venue.name}: `allows_hanging_installations=True` ({venue.provenance_label()}).")
        else:
            add("venue_installations", [venue], S.CONFLICT, f"{what}, but the venue does not allow them.",
                f"{venue.name}: `allows_hanging_installations=False` ({venue.provenance_label()}).",
                "Use free-standing structures (floor arches, pillars) instead.")

    flames = [w for w in FLAME_WORDS if re.search(rf"\b{w}\b", text)]
    if flames:
        allowed = venue_policy("allows_open_flame")
        what = f"Mood board uses {', '.join(flames)}"
        if venue is None or allowed is None:
            add("open_flame", [venue], S.NEEDS_VERIFICATION, f"{what}; open-flame rules unknown.",
                f"{venue.name}: `allows_open_flame` not recorded." if venue else "No venue chosen.",
                "Ask whether real candles are allowed; LED candles are the safe fallback.")
        elif allowed:
            add("open_flame", [venue], S.COMPATIBLE, f"{what}; the venue allows open flame.",
                f"{venue.name}: `allows_open_flame=True` ({venue.provenance_label()}).")
        else:
            add("open_flame", [venue], S.CONFLICT, f"{what}, but the venue bans open flame.",
                f"{venue.name}: `allows_open_flame=False` ({venue.provenance_label()}).",
                "Use LED candles and battery lanterns.")

    decorator, florist = picks.get("decorator"), picks.get("decor")
    if decorator and florist:
        overlap = any("floral" in e.lower() or "flower" in e.lower() or "florist" in e.lower()
                      for e in decorator.style_evidence)
        add("florist_decorator_scope", [decorator, florist], S.NEEDS_VERIFICATION,
            "Both may provide florals; agree who does flowers vs structures." if overlap
            else "Separate scopes expected (decorator: structures/stage; florist: flowers), not yet confirmed.",
            "Decorator evidence mentions florals." if overlap else "No evidence the decorator offers florals.",
            "Confirm the scope split in writing before booking either.")

    if any(w in text for w in LIGHTING_WORDS):
        lighting = picks.get("lighting")
        add("lighting_needed", [lighting], S.COMPATIBLE if lighting else S.NEEDS_VERIFICATION,
            "Lighting is part of the look; a lighting specialist is shortlisted." if lighting
            else "Lighting is part of the look but no lighting specialist was found.",
            f"Style profile lighting: {profile.lighting or 'mentioned in decor'}.",
            None if lighting else "Ask the decorator whether lighting is included, or search for a lighting vendor.")

    if any(w in text for w in RENTAL_WORDS):
        rentals = picks.get("rentals")
        add("rentals_needed", [rentals], S.COMPATIBLE if rentals else S.NEEDS_VERIFICATION,
            "Furniture/linen rentals are needed; a rental company is shortlisted." if rentals
            else "Furniture/linen rentals are needed but no rental company was found.",
            "Style profile decor elements.", None if rentals else "Ask the decorator whether rentals are included.")

    need_h = {"minimal": 3, "standard": 5, "luxe": 8}[style_tier(profile)]
    access = venue_policy("setup_access_hours_before")
    if venue is None or access is None:
        add("design_setup_time", [venue], S.NEEDS_VERIFICATION,
            f"This design needs about {need_h}h of setup (EventOS estimate); venue access unknown.",
            f"{venue.name}: `setup_access_hours_before` not recorded." if venue else "No venue chosen.",
            "Confirm venue access time with the decorator's setup plan.")
    elif access >= need_h:
        add("design_setup_time", [venue], S.COMPATIBLE,
            f"Venue gives {access:g}h; this design needs about {need_h}h (EventOS estimate).",
            f"{venue.name}: `setup_access_hours_before={access:g}` ({venue.provenance_label()}).")
    else:
        add("design_setup_time", [venue], S.CONFLICT,
            f"This design needs about {need_h}h of setup (EventOS estimate) but the venue allows {access:g}h.",
            f"{venue.name}: `setup_access_hours_before={access:g}` ({venue.provenance_label()}).",
            "Simplify installations, pre-build off-site, or negotiate earlier access.")

    curfew = venue_policy("curfew")
    add("teardown", [venue], S.NEEDS_VERIFICATION,
        f"Teardown must finish after the {curfew} curfew; window not confirmed." if curfew
        else "Teardown window and overnight storage rules are unknown.",
        f"{venue.name}: curfew {curfew}." if venue and curfew else "Not recorded.",
        "Confirm teardown time and whether decor can stay overnight.")
    return results


# ------------------------------------------------------------------ estimate
@dataclass
class EstimateLine:
    item: str
    amount: Decimal
    basis: str


@dataclass
class DesignEstimate:
    tier: str
    guests: int
    guests_assumed: bool
    lines: list[EstimateLine]
    total: Decimal
    low: Decimal
    high: Decimal
    allocation: Decimal | None
    alternatives: list[tuple[str, Decimal]] = field(default_factory=list)

    @property
    def over_by(self) -> Decimal | None:
        if self.allocation is None:
            return None
        return money(self.total - self.allocation)


def estimate_design(profile: StudioStyleProfile, brief: EventBrief, allocation: Decimal | None) -> DesignEstimate:
    """Benchmark-based decor estimate (EventOS planning benchmarks, USD). Not a vendor quote."""
    tier = style_tier(profile)
    m = TIER_MULTIPLIER[tier]
    guests = brief.guest_count or 100
    tables = math.ceil(guests / 10)
    text = profile_text(profile)
    stage = "Mandap / stage decoration" if "mandap" in text or (brief.theme and "indian" in brief.theme.lower()) \
        else "Ceremony arch / stage decoration"
    lighting_base = Decimal("900") if any(w in text for w in LIGHTING_WORDS) else Decimal("400")
    raw = [
        ("Flowers (bouquets, ceremony florals)", Decimal("1800") * m, f"benchmark x {tier}"),
        (stage, Decimal("2500") * m, f"benchmark x {tier}"),
        (f"Table settings & centerpieces ({tables} tables)", Decimal("110") * tables * m, f"$110/table x {tier}"),
        ("Lighting", lighting_base * m, f"benchmark x {tier}"),
        ("Entrance decor", Decimal("700") * m, f"benchmark x {tier}"),
        (f"Furniture & rentals ({guests} guests)", Decimal("12") * guests * m, f"$12/guest x {tier}"),
    ]
    lines = [EstimateLine(n, money(a), b) for n, a, b in raw]
    subtotal = sum((line.amount for line in lines), Decimal("0"))
    lines.append(EstimateLine("Installation & labor", money(subtotal * Decimal("0.15")), "15% of items"))
    lines.append(EstimateLine("Delivery & setup", money(Decimal("450")), "flat benchmark"))
    total = money(sum((line.amount for line in lines), Decimal("0")))
    est = DesignEstimate(tier, guests, brief.guest_count is None, lines, total,
                         money(total * Decimal("0.75")), money(total * Decimal("1.25")), allocation)
    if allocation is not None and total > allocation:
        est.alternatives = _alternatives(est)
    return est


def _alternatives(est: DesignEstimate) -> list[tuple[str, Decimal]]:
    """Savings that keep the aesthetic, largest first (deterministic)."""
    by = {line.item.split(" (")[0]: line.amount for line in est.lines}
    options = [
        ("Greenery-forward centerpieces on half the tables (keeps the palette)",
         money(by.get("Table settings & centerpieces", Decimal("0")) * Decimal("0.25"))),
        ("Reuse ceremony florals at the reception", money(by.get("Flowers", Decimal("0")) * Decimal("0.30"))),
        ("Rent statement furniture only for the head table and lounge",
         money(by.get("Furniture & rentals", Decimal("0")) * Decimal("0.50"))),
        ("One statement entrance piece instead of full entrance styling",
         money(by.get("Entrance decor", Decimal("0")) * Decimal("0.50"))),
    ]
    if est.tier == "luxe":
        options.insert(0, ("Keep luxe styling for the stage only; standard elsewhere",
                           money(est.total * Decimal("0.25"))))
    return sorted([o for o in options if o[1] > 0], key=lambda o: o[1], reverse=True)


def vendor_style_brief(p: StudioStyleProfile) -> str:
    """How the look is described to vendors (not the chat sentence)."""
    head = p.theme or "Our mood board"
    return f"{head}. {p.overall_aesthetic}" if p.overall_aesthetic else head


def _short(items: list[str], n: int) -> list[str]:
    """'roses (white, peach)' -> 'roses'; 'white/ivory' -> 'white'; at most 3 words each."""
    out = []
    for it in items[:n]:
        words = re.split(r"[(/;]", it)[0].split()[:3]
        while words and words[-1].lower() in {"and", "with", "of", "on", "in", "&"}:
            words.pop()
        out.append(" ".join(words))
    return [x for x in out if x]


def style_summary(p: StudioStyleProfile, event_word: str = "wedding") -> str:
    """One natural sentence the user can confirm or correct."""
    bits = []
    if p.color_palette:
        bits.append(f"a {', '.join(_short(p.color_palette, 3))} palette")
    if p.flowers:
        bits.append(", ".join(_short(p.flowers, 2)))
    if p.decor_elements:
        bits.append(", ".join(_short(p.decor_elements, 2)))
    theme = (p.theme or f"{event_word} style").lower()
    tail = f" with {', '.join(bits[:-1]) + ' and ' + bits[-1] if len(bits) > 1 else bits[0]}" if bits else ""
    return f"Based on your selections, you're leaning toward {('an ' if theme[:1] in 'aeiou' else 'a ')}{theme}{tail}."


__all__ = ["DESIGN_CATEGORIES", "DESIGN_LABELS", "collect_evidence", "score_style", "dedupe_across_categories",
           "evaluate_design", "estimate_design", "DesignEstimate", "style_summary", "style_tier", "fmt_usd"]
