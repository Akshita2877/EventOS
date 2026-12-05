"""Vendor Discovery Agent.

Searches live (Google Places) or demo providers per category concurrently, converts results
into ``Vendor`` records with explicit provenance, filters out vendors that cannot serve the
event, and ranks the rest with a transparent, deterministic score.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from decimal import Decimal

from eventos.agents.budget import allocate, estimate_price, money
from eventos.integrations.places_provider import (
    DemoVendorProvider,
    DiscoveryProvider,
    ProviderError,
    VendorCandidate,
)
from eventos.models.event import EventBrief, InspirationProfile
from eventos.models.vendor import (
    Availability,
    DataSource,
    PriceBasis,
    Vendor,
    VendorCategory,
    VendorPolicies,
    Verification,
)

log = logging.getLogger("eventos.discovery")

# The core plan categories (budget lines, auto-selection). Design categories are discovered on demand.
ALL_CATEGORIES = ("venue", "catering", "photography", "decor")


@dataclass
class DiscoveryResult:
    vendors: dict[str, list[Vendor]]
    source_used: dict[str, str]
    notes: list[str] = field(default_factory=list)
    degraded_reason: str | None = None


class VendorDiscoveryAgent:
    def __init__(
        self,
        demo: DemoVendorProvider,
        places: DiscoveryProvider | None = None,
        vendor_source: str = "auto",
    ):
        self.demo = demo
        self.places = places
        self.vendor_source = vendor_source

    def _choose_source(self, override: str | None) -> str:
        wanted = override or self.vendor_source
        if wanted == "google" or (wanted == "auto" and self.places is not None):
            return "google" if self.places is not None else "demo"
        return "demo"

    async def discover(
        self,
        brief: EventBrief,
        inspiration: InspirationProfile | None = None,
        categories: tuple[str, ...] = ALL_CATEGORIES,
        source_override: str | None = None,
    ) -> DiscoveryResult:
        if not brief.location or not brief.guest_count:
            raise ValueError("location and guest count are required before vendor discovery")
        source = self._choose_source(source_override)
        notes: list[str] = []
        if (source_override or self.vendor_source) == "google" and self.places is None:
            notes.append("Live search requested but GOOGLE_MAPS_API_KEY is not set; using DEMO data.")

        async def one(cat: str) -> tuple[str, list[Vendor], str, str | None]:
            keywords = self._keywords(brief, inspiration, cat)
            if source == "google":
                try:
                    cands = await self.places.search(cat, brief.location, keywords, limit=6)
                    return cat, [self._to_vendor(c, brief) for c in cands], "google_places", None
                except ProviderError as exc:
                    err = f"{cat}: live search failed ({exc}); fell back to DEMO data"
                    log.warning(err)
                    cands = await self.demo.search(cat, brief.location, keywords)
                    return cat, [self._to_vendor(c, brief) for c in cands], "demo", err
            cands = await self.demo.search(cat, brief.location, keywords)
            return cat, [self._to_vendor(c, brief) for c in cands], "demo", None

        results = await asyncio.gather(*(one(c) for c in categories))
        vendors: dict[str, list[Vendor]] = {}
        used: dict[str, str] = {}
        errors: list[str] = []
        for cat, vs, src, err in results:
            vendors[cat] = self.rank(self.filter(vs, brief), brief, inspiration)
            used[cat] = src
            if err:
                errors.append(err)
        if "demo" in used.values() and not self.demo.covers_location(brief.location):
            notes.append(
                f"Demo vendors are fictional San Jose-area businesses; your event is in {brief.location}."
            )
        notes.extend(errors)
        return DiscoveryResult(
            vendors=vendors,
            source_used=used,
            notes=notes,
            degraded_reason="; ".join(errors) if errors else None,
        )

    # ------------------------------------------------------------- conversion
    def _to_vendor(self, c: VendorCandidate, brief: EventBrief) -> Vendor:
        guests = brief.guest_count or 0
        if c.source == "demo":
            if c.simulated_price_per_guest is not None:
                price = money(Decimal(str(c.simulated_price_per_guest)) * guests)
                note = f"simulated ${c.simulated_price_per_guest}/guest x {guests} guests (demo data)"
            elif c.simulated_price is not None:
                price, note = money(c.simulated_price), "simulated price (demo data)"
            else:
                price, note = None, None
            policies = VendorPolicies.model_validate(c.policies)
            return Vendor(
                event_id=brief.event_id,
                name=c.name,
                category=VendorCategory(c.category),
                address=c.address,
                location=c.location,
                rating=c.rating,
                rating_count=c.rating_count,
                email=c.email,
                source=DataSource.DEMO,
                external_id=c.external_id,
                price_estimate=price,
                price_basis=PriceBasis.SIMULATED if price is not None else PriceBasis.UNKNOWN,
                price_note=note,
                availability=Availability.SIMULATED_AVAILABLE if c.simulated_available else Availability.UNVERIFIED,
                verification=Verification.DEMO_FICTIONAL,
                policies=policies,
                tags=c.tags,
            )
        core = c.category in ALL_CATEGORIES
        est = estimate_price(c.category, guests, c.price_level) if core else None
        level = c.price_level.replace("PRICE_LEVEL_", "").lower() if c.price_level else "unknown"
        return Vendor(
            event_id=brief.event_id,
            name=c.name,
            category=VendorCategory(c.category),
            address=c.address,
            location=c.location,
            latitude=c.latitude,
            longitude=c.longitude,
            rating=c.rating,
            rating_count=c.rating_count,
            website=c.website,
            phone=c.phone,
            source=DataSource.GOOGLE_PLACES,
            external_id=c.external_id,
            source_url=c.source_url,
            image_url=c.image_url,
            image_attribution=c.photo_attribution,
            price_estimate=est,
            price_basis=PriceBasis.ESTIMATED if est is not None else PriceBasis.UNKNOWN,
            price_note=(f"EventOS estimate from category benchmark (Google price level: {level}); not a vendor price"
                        if est is not None else "Price unavailable from the listing"),
            description=c.description,
            price_level=c.price_level,
            availability=Availability.UNVERIFIED,
            verification=Verification.LISTING_VERIFIED,
            policies=VendorPolicies(),
            tags=c.tags,
            excluded_reason=(
                f"business status {c.business_status}"
                if c.business_status and c.business_status != "OPERATIONAL"
                else None
            ),
        )

    # --------------------------------------------------------------- filtering
    def filter(self, vendors: list[Vendor], brief: EventBrief) -> list[Vendor]:
        guests = brief.guest_count or 0
        out = []
        for v in vendors:
            p = v.policies
            reason = v.excluded_reason
            if reason is None and v.category == VendorCategory.VENUE and p.max_capacity is not None:
                if p.max_capacity < guests:
                    reason = f"capacity {p.max_capacity} < {guests} guests"
            if reason is None and v.category == VendorCategory.CATERING and p.max_guests is not None:
                if p.max_guests < guests:
                    reason = f"serves at most {p.max_guests} guests (< {guests})"
            out.append(v.model_copy(update={"excluded_reason": reason, "shortlisted": reason is None}))
        return out

    # ----------------------------------------------------------------- ranking
    @staticmethod
    def _keywords(brief: EventBrief, insp: InspirationProfile | None, category: str) -> list[str]:
        words: list[str] = []
        if brief.theme:
            words += brief.theme.lower().split()
        if category == "venue":
            words += [w.lower() for w in brief.venue_preferences]
        if insp:
            words += [w.lower() for w in insp.vendor_hints.get(category, [])]
            words += [w.lower() for w in insp.style_keywords[:3]]
        return list(dict.fromkeys(w for w in words if len(w) > 2))

    def rank(
        self, vendors: list[Vendor], brief: EventBrief, insp: InspirationProfile | None
    ) -> list[Vendor]:
        alloc = allocate(brief.budget) if brief.budget else {}
        ranked = []
        for v in vendors:
            reasons: list[str] = []
            score = 0.0
            if v.rating is not None:
                score += (v.rating / 5) * 35
                reasons.append(f"rating {v.rating}")
            else:
                score += 15
                reasons.append("no rating available")
            if v.rating_count:
                score += min(math.log10(v.rating_count + 1) / 3, 1) * 10
            haystack = " ".join([v.name.lower(), *[t.lower() for t in v.tags]])
            hits = [k for k in self._keywords(brief, insp, v.category.value) if k in haystack]
            score += min(len(hits) * 5, 25)
            if hits:
                reasons.append("matches " + ", ".join(hits[:4]))
            cap = alloc.get(v.category.value)
            if v.price_estimate is not None and cap:
                if v.price_estimate <= cap:
                    score += 20
                    reasons.append("within category allocation")
                else:
                    score += 20 * float(cap / v.price_estimate)
                    reasons.append(f"above allocation (${cap:,.0f})")
            known = sum(1 for val in v.policies.model_dump().values() if val is not None)
            score += min(known, 5) * 2
            if v.website:
                score += 2
            if not v.shortlisted:
                score = 0.0
            ranked.append(v.model_copy(update={"relevance_score": round(score, 1), "ranking_reasons": reasons}))
        return sorted(ranked, key=lambda x: (x.shortlisted, x.relevance_score), reverse=True)
