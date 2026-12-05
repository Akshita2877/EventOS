from decimal import Decimal

from eventos.agents.compatibility import CompatibilityEngine, overall_status
from eventos.models.booking import CompatibilityStatus as S
from eventos.models.event import EventBrief
from eventos.models.vendor import DataSource, Vendor, VendorCategory, VendorPolicies

BRIEF = EventBrief(guest_count=150, budget=Decimal("35000"), dietary_requirements=["vegetarian"],
                   accessibility_requirements=["wheelchair accessible"])


def v(name, cat, source=DataSource.DEMO, ext=None, **pol):
    return Vendor(event_id=BRIEF.event_id, name=name, category=VendorCategory(cat), source=source,
                  external_id=ext or name, policies=VendorPolicies(**pol))


def by_rule(results):
    return {r.rule: r for r in results}


VENUE_OK = dict(max_capacity=200, allows_external_catering=True, has_kitchen=True, setup_access_hours_before=6,
                delivery_window="08:00-14:00", curfew="23:00", external_vendor_fee=Decimal("750"),
                requires_vendor_insurance=True, wheelchair_accessible=True)


def test_fully_compatible_plan_with_fee():
    venue = v("Venue", "venue", **VENUE_OK)
    cat = v("Cater", "catering", max_guests=200, requires_kitchen=True, setup_hours_needed=3,
            vendor_delivery_window="09:00-12:00", has_insurance=True, dietary_options=["vegetarian"])
    res = by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": cat}))
    assert res["external_catering"].status == S.COMPATIBLE
    assert res["external_catering"].extra_cost == Decimal("750")
    assert res["kitchen"].status == S.COMPATIBLE
    assert overall_status(list(res.values())) == S.COMPATIBLE


def test_venue_bans_external_caterer():
    venue = v("Venue", "venue", allows_external_catering=False, in_house_caterer_id="house")
    outsider = v("Outside", "catering", ext="outside")
    res = by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": outsider}))
    assert res["external_catering"].status == S.CONFLICT
    assert res["external_catering"].follow_up
    in_house = v("House", "catering", ext="house")
    res2 = by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": in_house}))
    assert res2["external_catering"].status == S.COMPATIBLE


def test_unknown_policies_need_verification_never_assumed():
    venue = v("Live Venue", "venue", source=DataSource.GOOGLE_PLACES)
    cat = v("Live Cater", "catering", source=DataSource.GOOGLE_PLACES)
    results = CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": cat})
    assert results and all(r.status == S.NEEDS_VERIFICATION for r in results)
    assert all("Google Places listing has no" in r.evidence for r in results)


def test_setup_and_delivery_conflicts():
    venue = v("Venue", "venue", **VENUE_OK)
    decor = v("Decor", "decor", setup_hours_needed=8, vendor_delivery_window="06:00-07:30", has_insurance=True)
    res = by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "decor": decor}))
    assert res["setup_access_decor"].status == S.CONFLICT
    assert res["delivery_window_decor"].status == S.CONFLICT


def test_kitchen_conflict_and_mobile_kitchen():
    venue = v("Venue", "venue", **{**VENUE_OK, "has_kitchen": False})
    needs = v("Needs", "catering", requires_kitchen=True)
    mobile = v("Mobile", "catering", requires_kitchen=False)
    assert by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": needs}))["kitchen"].status == S.CONFLICT
    assert by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": mobile}))["kitchen"].status == S.COMPATIBLE


def test_curfew_capacity_dietary_and_accessibility():
    venue = v("Venue", "venue", max_capacity=120, curfew="22:00", wheelchair_accessible=False)
    cat = v("Cater", "catering", max_guests=200, dietary_options=["vegan"])
    res = by_rule(CompatibilityEngine().evaluate(BRIEF, {"venue": venue, "catering": cat}))
    assert res["venue_capacity"].status == S.CONFLICT
    assert res["venue_curfew"].status == S.CONFLICT
    assert res["venue_accessibility"].status == S.CONFLICT
    assert res["dietary"].status == S.CONFLICT


def test_photographer_overtime_costed():
    photo = v("Photo", "photography", coverage_hours=6, overtime_rate_per_hour=Decimal("300"))
    r = by_rule(CompatibilityEngine().evaluate(BRIEF, {"photography": photo}))["photographer_timeline"]
    assert r.status == S.COMPATIBLE and r.extra_cost == Decimal("300.00") and r.cost_label == "overtime"
    no_ot = v("Photo2", "photography", coverage_hours=4)
    assert by_rule(CompatibilityEngine().evaluate(BRIEF, {"photography": no_ot}))["photographer_timeline"].status == S.CONFLICT


def test_missing_venue_flagged():
    cat = v("Cater", "catering", max_guests=200, dietary_options=["vegetarian"])
    res = by_rule(CompatibilityEngine().evaluate(BRIEF, {"catering": cat}))
    assert res["venue_selected"].status == S.NEEDS_VERIFICATION


def test_every_result_has_explanation_and_evidence():
    venue = v("Venue", "venue", **VENUE_OK)
    for r in CompatibilityEngine().evaluate(BRIEF, {"venue": venue}):
        assert r.explanation and r.evidence and r.vendor_names


def test_verification_items_sorted_by_priority():
    from eventos.agents.compatibility import rule_priority
    from eventos.core.orchestrator import CompatibilityOutcome
    from eventos.main_agent.formatters import compatibility_text

    venue = v("Live Venue", "venue", source=DataSource.GOOGLE_PLACES)
    cat = v("Live Cater", "catering", source=DataSource.GOOGLE_PLACES)
    photo = v("Live Photo", "photography", source=DataSource.GOOGLE_PLACES)
    selected = {"venue": venue, "catering": cat, "photography": photo}
    results = CompatibilityEngine().evaluate(BRIEF, selected)
    text = compatibility_text(CompatibilityOutcome(results, overall_status(results), selected, brief=BRIEF))
    assert text.startswith("## Detailed Enquiry Required")
    assert "Evidence:" not in text  # concise view
    order = ["Venue capacity", "Outside caterers", "Caterer headcount", "Wheelchair access",
             "Dietary menus", "Kitchen", "Venue end time", "Insurance", "Photo coverage"]
    positions = [text.index(f"**{label}**") for label in order]
    assert positions == sorted(positions)
    assert rule_priority("venue_capacity") < rule_priority("insurance_decor") < rule_priority("photographer_timeline")
    assert "Can you serve 150 guests?" in text and "vegetarian" in text
