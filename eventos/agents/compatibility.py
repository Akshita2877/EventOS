"""Vendor Compatibility Engine.

Deterministic rules that check whether the *selected* vendors can actually work together.
Each rule yields COMPATIBLE, CONFLICT or NEEDS_VERIFICATION with an explanation, the
evidence it relied on, and a follow-up action. Unknown policy values always produce
NEEDS_VERIFICATION; nothing unknown is ever assumed true.
"""

from __future__ import annotations

from decimal import Decimal

from eventos.models.booking import CompatibilityResult
from eventos.models.booking import CompatibilityStatus as S
from eventos.models.event import EventBrief
from eventos.models.vendor import DataSource, Vendor

# Assumed reception timeline when the user hasn't given one. Reported in evidence.
DEFAULT_TIMELINE = ("16:00", "23:00")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def _window(spec: str | None) -> tuple[int, int] | None:
    if not spec or "-" not in spec:
        return None
    try:
        a, b = spec.split("-", 1)
        return _minutes(a), _minutes(b)
    except ValueError:
        return None


def _evidence(vendor: Vendor, field: str, value) -> str:
    if value is None:
        if vendor.source == DataSource.GOOGLE_PLACES:
            return f"{vendor.name}: Google Places listing has no `{field}` policy data."
        return f"{vendor.name}: `{field}` is not recorded."
    origin = {
        DataSource.DEMO: "demo dataset (simulated policy)",
        DataSource.GOOGLE_PLACES: "Google Places listing",
        DataSource.USER: "user-provided",
    }[vendor.source]
    return f"{vendor.name}: `{field}={value}` from {origin}."


class CompatibilityEngine:
    def __init__(self, timeline: tuple[str, str] = DEFAULT_TIMELINE):
        self.timeline = timeline

    @property
    def required_hours(self) -> float:
        start, end = (_minutes(t) for t in self.timeline)
        return (end - start) / 60

    def evaluate(self, brief: EventBrief, selected: dict[str, Vendor]) -> list[CompatibilityResult]:
        results: list[CompatibilityResult] = []
        venue = selected.get("venue")
        catering = selected.get("catering")
        decor = selected.get("decor")
        photo = selected.get("photography")

        def add(rule, vendors, status, explanation, evidence, follow_up=None, **extra):
            results.append(
                CompatibilityResult(
                    event_id=brief.event_id,
                    rule=rule,
                    vendor_ids=[v.vendor_id for v in vendors],
                    vendor_names=[v.name for v in vendors],
                    status=status,
                    explanation=explanation,
                    evidence=evidence,
                    follow_up=follow_up,
                    **extra,
                )
            )

        if venue is None:
            if selected:
                add("venue_selected", list(selected.values()), S.NEEDS_VERIFICATION,
                    "No venue is selected, so venue-dependent checks (catering policy, setup access, "
                    "delivery windows) cannot run.", "No venue in current selections.",
                    "Select a venue, then re-run compatibility.")
        else:
            self._venue_checks(brief, venue, add)
            if catering:
                self._venue_catering(brief, venue, catering, add)
            for vendor in (catering, decor):
                if vendor:
                    self._setup_access(venue, vendor, add)
                    self._delivery(venue, vendor, add)
            for vendor in (catering, decor, photo):
                if vendor:
                    self._insurance(venue, vendor, add)
        if catering:
            self._catering_checks(brief, catering, add)
        if photo:
            self._photo_timeline(photo, add)
        return results

    # ---------------------------------------------------------------- rules
    def _venue_checks(self, brief, venue, add):
        p = venue.policies
        if brief.guest_count:
            if p.max_capacity is None:
                add("venue_capacity", [venue], S.NEEDS_VERIFICATION,
                    f"Venue capacity is unknown for {brief.guest_count} guests.",
                    _evidence(venue, "max_capacity", None), "Ask the venue for its seated capacity.")
            elif p.max_capacity >= brief.guest_count:
                add("venue_capacity", [venue], S.COMPATIBLE,
                    f"Capacity {p.max_capacity} covers {brief.guest_count} guests.",
                    _evidence(venue, "max_capacity", p.max_capacity))
            else:
                add("venue_capacity", [venue], S.CONFLICT,
                    f"Capacity {p.max_capacity} is below {brief.guest_count} guests.",
                    _evidence(venue, "max_capacity", p.max_capacity),
                    "Choose a larger venue or reduce the guest list.")
        if any("wheelchair" in a.lower() for a in brief.accessibility_requirements):
            if p.wheelchair_accessible is None:
                add("venue_accessibility", [venue], S.NEEDS_VERIFICATION,
                    "Wheelchair access is required but not confirmed for this venue.",
                    _evidence(venue, "wheelchair_accessible", None), "Confirm step-free access and restrooms.")
            elif p.wheelchair_accessible:
                add("venue_accessibility", [venue], S.COMPATIBLE, "Venue is wheelchair accessible.",
                    _evidence(venue, "wheelchair_accessible", True))
            else:
                add("venue_accessibility", [venue], S.CONFLICT, "Venue is not wheelchair accessible.",
                    _evidence(venue, "wheelchair_accessible", False), "Choose an accessible venue.")
        end = self.timeline[1]
        if p.curfew is None:
            add("venue_curfew", [venue], S.NEEDS_VERIFICATION,
                f"Venue end-time/curfew is unknown; planned end is {end} (assumed timeline).",
                _evidence(venue, "curfew", None), "Ask the venue for its latest end time.")
        elif _minutes(p.curfew) >= _minutes(end):
            add("venue_curfew", [venue], S.COMPATIBLE,
                f"Curfew {p.curfew} allows the planned {end} finish (assumed timeline).",
                _evidence(venue, "curfew", p.curfew))
        else:
            add("venue_curfew", [venue], S.CONFLICT,
                f"Curfew {p.curfew} is before the planned {end} finish (assumed timeline "
                f"{self.timeline[0]}-{end}).",
                _evidence(venue, "curfew", p.curfew), "Shorten the reception or choose another venue.")

    def _venue_catering(self, brief, venue, caterer, add):
        p = venue.policies
        pair = [venue, caterer]
        is_in_house = p.in_house_caterer_id is not None and p.in_house_caterer_id == caterer.external_id
        if is_in_house:
            add("external_catering", pair, S.COMPATIBLE,
                "The caterer is the venue's own in-house kitchen.",
                _evidence(venue, "in_house_caterer_id", p.in_house_caterer_id))
        elif p.allows_external_catering is None:
            add("external_catering", pair, S.NEEDS_VERIFICATION,
                "Unknown whether the venue permits outside caterers.",
                _evidence(venue, "allows_external_catering", None),
                "Ask the venue whether external caterers are allowed and at what fee.")
        elif p.allows_external_catering:
            fee = p.external_vendor_fee or Decimal("0")
            add("external_catering", pair, S.COMPATIBLE,
                "Venue permits outside caterers" + (f" with a ${fee:,.0f} external-vendor fee." if fee else "."),
                _evidence(venue, "allows_external_catering", True)
                + (" " + _evidence(venue, "external_vendor_fee", fee) if fee else ""),
                "Include the external-vendor fee in the budget." if fee else None,
                extra_cost=fee, cost_vendor_id=venue.vendor_id if fee else None,
                cost_label="external vendor fee" if fee else None)
        else:
            add("external_catering", pair, S.CONFLICT,
                "Venue does not allow outside caterers; only its in-house caterer may serve.",
                _evidence(venue, "allows_external_catering", False),
                "Use the venue's in-house caterer or choose a different venue.")

        needs = caterer.policies.requires_kitchen
        has = p.has_kitchen
        if needs is False:
            add("kitchen", pair, S.COMPATIBLE, "Caterer is self-sufficient (no venue kitchen needed).",
                _evidence(caterer, "requires_kitchen", False))
        elif needs is None or has is None:
            unknown = caterer if needs is None else venue
            field = "requires_kitchen" if needs is None else "has_kitchen"
            add("kitchen", pair, S.NEEDS_VERIFICATION,
                "Cannot confirm the caterer's kitchen needs can be met.",
                _evidence(unknown, field, None), "Confirm kitchen facilities with both vendors.")
        elif has:
            add("kitchen", pair, S.COMPATIBLE, "Caterer needs a kitchen and the venue has one.",
                _evidence(venue, "has_kitchen", True))
        else:
            add("kitchen", pair, S.CONFLICT, "Caterer needs a kitchen but the venue has none.",
                _evidence(venue, "has_kitchen", False),
                "Choose a caterer with a mobile kitchen or rent a kitchen setup.")

    def _setup_access(self, venue, vendor, add):
        access = venue.policies.setup_access_hours_before
        needed = vendor.policies.setup_hours_needed
        rule = f"setup_access_{vendor.category.value}"
        if access is None or needed is None:
            unknown = venue if access is None else vendor
            field = "setup_access_hours_before" if access is None else "setup_hours_needed"
            add(rule, [venue, vendor], S.NEEDS_VERIFICATION,
                "Cannot confirm the vendor has enough setup time at the venue.",
                _evidence(unknown, field, None), "Confirm setup access time with the venue and vendor.")
        elif access >= needed:
            add(rule, [venue, vendor], S.COMPATIBLE,
                f"Venue gives {access:g}h setup access; vendor needs {needed:g}h.",
                _evidence(venue, "setup_access_hours_before", access) + " "
                + _evidence(vendor, "setup_hours_needed", needed))
        else:
            add(rule, [venue, vendor], S.CONFLICT,
                f"Vendor needs {needed:g}h to set up but the venue allows only {access:g}h.",
                _evidence(venue, "setup_access_hours_before", access) + " "
                + _evidence(vendor, "setup_hours_needed", needed),
                "Negotiate earlier access, simplify the setup, or choose another vendor.")

    def _delivery(self, venue, vendor, add):
        vw = _window(venue.policies.delivery_window)
        dw = _window(vendor.policies.vendor_delivery_window)
        rule = f"delivery_window_{vendor.category.value}"
        if vw is None or dw is None:
            unknown = venue if vw is None else vendor
            field = "delivery_window" if vw is None else "vendor_delivery_window"
            add(rule, [venue, vendor], S.NEEDS_VERIFICATION,
                "Delivery windows could not be compared.", _evidence(unknown, field, None),
                "Confirm delivery/load-in times with both vendors.")
        elif max(vw[0], dw[0]) < min(vw[1], dw[1]):
            add(rule, [venue, vendor], S.COMPATIBLE,
                f"Delivery windows overlap ({venue.policies.delivery_window} vs "
                f"{vendor.policies.vendor_delivery_window}).",
                _evidence(venue, "delivery_window", venue.policies.delivery_window) + " "
                + _evidence(vendor, "vendor_delivery_window", vendor.policies.vendor_delivery_window))
        else:
            add(rule, [venue, vendor], S.CONFLICT,
                f"No overlap between venue deliveries ({venue.policies.delivery_window}) and vendor "
                f"deliveries ({vendor.policies.vendor_delivery_window}).",
                _evidence(venue, "delivery_window", venue.policies.delivery_window) + " "
                + _evidence(vendor, "vendor_delivery_window", vendor.policies.vendor_delivery_window),
                "Ask either party to adjust delivery times.")

    def _insurance(self, venue, vendor, add):
        req = venue.policies.requires_vendor_insurance
        has = vendor.policies.has_insurance
        rule = f"insurance_{vendor.category.value}"
        if req is False:
            return
        if req is None:
            add(rule, [venue, vendor], S.NEEDS_VERIFICATION,
                "Unknown whether the venue requires vendor liability insurance.",
                _evidence(venue, "requires_vendor_insurance", None), "Ask the venue about insurance rules.")
        elif has is None:
            add(rule, [venue, vendor], S.NEEDS_VERIFICATION,
                "Venue requires vendor insurance; this vendor's coverage is unconfirmed.",
                _evidence(vendor, "has_insurance", None), "Request a certificate of insurance.")
        elif has:
            add(rule, [venue, vendor], S.COMPATIBLE, "Venue requires insurance and the vendor carries it.",
                _evidence(vendor, "has_insurance", True))
        else:
            add(rule, [venue, vendor], S.CONFLICT, "Venue requires insurance; vendor has none.",
                _evidence(vendor, "has_insurance", False), "Choose an insured vendor.")

    def _catering_checks(self, brief, caterer, add):
        p = caterer.policies
        if brief.guest_count:
            if p.max_guests is None:
                add("catering_capacity", [caterer], S.NEEDS_VERIFICATION,
                    f"Unknown whether the caterer can serve {brief.guest_count} guests.",
                    _evidence(caterer, "max_guests", None), "Ask for the caterer's maximum headcount.")
            elif p.max_guests >= brief.guest_count:
                add("catering_capacity", [caterer], S.COMPATIBLE,
                    f"Caterer serves up to {p.max_guests} guests.", _evidence(caterer, "max_guests", p.max_guests))
            else:
                add("catering_capacity", [caterer], S.CONFLICT,
                    f"Caterer serves at most {p.max_guests}; event has {brief.guest_count}.",
                    _evidence(caterer, "max_guests", p.max_guests), "Choose a larger caterer.")
        if brief.dietary_requirements:
            if p.dietary_options is None:
                add("dietary", [caterer], S.NEEDS_VERIFICATION,
                    f"Unknown whether {', '.join(brief.dietary_requirements)} menus are offered.",
                    _evidence(caterer, "dietary_options", None), "Ask the caterer for dietary menus.")
            else:
                offered = {d.lower() for d in p.dietary_options}
                missing = [d for d in brief.dietary_requirements if d.lower() not in offered]
                if missing:
                    add("dietary", [caterer], S.CONFLICT,
                        f"Caterer does not list: {', '.join(missing)}.",
                        _evidence(caterer, "dietary_options", p.dietary_options),
                        "Confirm a custom menu or choose another caterer.")
                else:
                    add("dietary", [caterer], S.COMPATIBLE,
                        f"Caterer covers {', '.join(brief.dietary_requirements)}.",
                        _evidence(caterer, "dietary_options", p.dietary_options))

    def _photo_timeline(self, photo, add):
        p = photo.policies
        need = self.required_hours
        span = f"{self.timeline[0]}-{self.timeline[1]} (assumed timeline)"
        if p.coverage_hours is None:
            add("photographer_timeline", [photo], S.NEEDS_VERIFICATION,
                f"Coverage hours unknown; the event needs ~{need:g}h ({span}).",
                _evidence(photo, "coverage_hours", None), "Ask for package coverage hours.")
        elif p.coverage_hours >= need:
            add("photographer_timeline", [photo], S.COMPATIBLE,
                f"{p.coverage_hours:g}h coverage covers the {need:g}h timeline {span}.",
                _evidence(photo, "coverage_hours", p.coverage_hours))
        elif p.overtime_rate_per_hour is not None:
            extra_h = Decimal(str(need - p.coverage_hours))
            cost = (extra_h * p.overtime_rate_per_hour).quantize(Decimal("0.01"))
            add("photographer_timeline", [photo], S.COMPATIBLE,
                f"{p.coverage_hours:g}h coverage needs {extra_h:g}h overtime to cover {span} "
                f"(${cost:,.2f} at ${p.overtime_rate_per_hour}/h).",
                _evidence(photo, "coverage_hours", p.coverage_hours) + " "
                + _evidence(photo, "overtime_rate_per_hour", p.overtime_rate_per_hour),
                "Add overtime to the photography budget.", extra_cost=cost,
                cost_vendor_id=photo.vendor_id, cost_label="overtime")
        else:
            add("photographer_timeline", [photo], S.CONFLICT,
                f"Only {p.coverage_hours:g}h coverage for a {need:g}h timeline and no overtime option.",
                _evidence(photo, "coverage_hours", p.coverage_hours),
                "Ask about overtime or choose another photographer.")


# Highest priority first: deal-breakers that make the plan impossible, then guest
# inclusion, then operations that can usually be worked around, then paperwork, then
# schedule items that only cost extra.
RULE_PRIORITY: tuple[str, ...] = (
    "venue_selected",
    "venue_capacity",
    "external_catering",
    "catering_capacity",
    "venue_accessibility",
    "dietary",
    "kitchen",
    "venue_curfew",
    "setup_access",
    "delivery_window",
    "insurance",
    "photographer_timeline",
)
_CATEGORY_ORDER = ("catering", "decor", "photography")


def rule_base(rule: str) -> str:
    """'setup_access_decor' -> 'setup_access'."""
    for prefix in ("setup_access", "delivery_window", "insurance"):
        if rule.startswith(prefix + "_"):
            return prefix
    return rule


def rule_priority(rule: str) -> tuple[int, int]:
    base = rule_base(rule)
    rank = RULE_PRIORITY.index(base) if base in RULE_PRIORITY else len(RULE_PRIORITY)
    suffix = rule[len(base) + 1 :] if rule != base else ""
    sub = _CATEGORY_ORDER.index(suffix) if suffix in _CATEGORY_ORDER else 0
    return rank, sub


def overall_status(results: list[CompatibilityResult]) -> S:
    statuses = {r.status for r in results}
    if S.CONFLICT in statuses:
        return S.CONFLICT
    if S.NEEDS_VERIFICATION in statuses:
        return S.NEEDS_VERIFICATION
    return S.COMPATIBLE
