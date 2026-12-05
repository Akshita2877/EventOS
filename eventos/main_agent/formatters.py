"""Render orchestrator results as chat-friendly Markdown (+ optional ASI interactive cards).

Every reply keeps simulated / estimated / live data visibly labeled.
"""

from __future__ import annotations

from decimal import Decimal

from uagents_core.contrib.protocols.chat.cards import (
    ButtonAction,
    ButtonNode,
    CarouselBadge,
    CarouselCardPayload,
    CarouselItem,
    CtaAction,
    CustomCardPayload,
    DetailCardPayload,
    DetailSummaryRow,
    FormCardPayload,
    FormField,
    FormFieldOption,
    GroupNode,
    ReviewCardPayload,
    ReviewSummaryRow,
    SectionNode,
)

from eventos.agents.budget import BudgetReport
from eventos.agents.compatibility import rule_base, rule_priority
from eventos.agents.contingency import ReplacementPlan
from eventos.agents.coordination import CoordinationReport
from eventos.agents.design_execution import (
    DESIGN_CATEGORIES,
    DESIGN_LABELS,
    style_summary,
)
from eventos.agents.event_understanding import UnderstandingResult
from eventos.agents.inspiration import InspirationResult
from eventos.agents.quotation import QuoteComparison
from eventos.core.orchestrator import (
    CompatibilityOutcome,
    DecisionOutcome,
    DiscoveryOutcome,
    EventStatusSummary,
    NegotiationOutcome,
)
from eventos.models.approval import Approval
from eventos.models.booking import CompatibilityStatus
from eventos.models.event import FIELD_QUESTIONS, EventBrief
from eventos.models.quotation import Quotation
from eventos.models.vendor import Vendor

STATUS_MARK = {
    CompatibilityStatus.COMPATIBLE: "OK",
    CompatibilityStatus.CONFLICT: "CONFLICT",
    CompatibilityStatus.NEEDS_VERIFICATION: "VERIFY",
}


def usd(x: Decimal | float | int | None) -> str:
    if x is None:
        return "n/a"
    x = Decimal(str(x))
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}"


def _title(cat: str) -> str:
    return {"venue": "Venue", "catering": "Catering", "photography": "Photography", "decor": "Decor & florals"}.get(
        cat, cat.title())


# --------------------------------------------------------------------- brief
def brief_text(b: EventBrief) -> str:
    rows = [
        ("Event", b.display_name()),
        ("Type", b.event_type.value if b.event_type else "-"),
        ("Location", b.location or "-"),
        ("Date", b.date.isoformat() if b.date else "-"),
        ("Guests", str(b.guest_count) if b.guest_count else "-"),
        ("Budget", f"{usd(b.budget)} {b.currency}" if b.budget else "-"),
        ("Theme", b.theme or "-"),
        ("Colors", ", ".join(b.color_palette) or "-"),
        ("Venue preferences", ", ".join(b.venue_preferences) or "-"),
        ("Dietary", ", ".join(b.dietary_requirements) or "-"),
        ("Accessibility", ", ".join(b.accessibility_requirements) or "-"),
    ]
    lines = [f"- **{k}:** {v}" for k, v in rows]
    return "\n".join(lines) + f"\n- **Event ID:** `{b.event_id}` (status: {b.status.value})"


def understanding_text(r: UnderstandingResult, is_new: bool) -> str:
    head = "## Event brief created" if is_new else "## Event brief updated"
    out = [head, brief_text(r.brief)]
    if r.updated_fields and not is_new:
        out.append("Updated: " + ", ".join(f.replace("_", " ") for f in r.updated_fields))
    if r.degraded_reason:
        out.append(f"_Note: {r.degraded_reason}_")
    if r.questions:
        out.append("### I still need\n" + "\n".join(f"- {q}" for q in r.questions))
    else:
        out.append("### Next\n- `plan everything` - discover vendors, check compatibility, budget and tasks\n"
                   "- `find inspiration` - browse photos and build a mood board for this event\n"
                   "- or step by step: `find vendors`, `budget`")
    return "\n\n".join(out)


def brief_card(b: EventBrief) -> DetailCardPayload:
    return DetailCardPayload(
        title=b.display_name(),
        summary_rows=[DetailSummaryRow(label=k, value=v) for k, v in (
            ("Date", b.date.isoformat() if b.date else "needed"),
            ("Guests", str(b.guest_count or "needed")),
            ("Budget", usd(b.budget) if b.budget else "needed"),
            ("Location", b.location or "needed"),
        )],
        ctas=[CtaAction(label="Plan everything", selection={"action": "plan"}, primary=True)],
    )


def next_steps_card(prompts: list[str]) -> CustomCardPayload:
    """Clickable suggested prompts: each button sends the prompt as if the user typed it."""
    buttons = [ButtonNode(type="button", label=p, primary=(i == 0),
                          action=ButtonAction(selection={"action": "say", "text": p}))
               for i, p in enumerate(prompts[:4])]
    return CustomCardPayload(root=SectionNode(
        type="section", title="Next steps",
        children=[GroupNode(type="group", direction="row", gap=8, children=buttons)]))


EVENT_FORM_FIELDS = {
    "event_type": FormField(name="event_type", kind="select", label="Event type", required=True,
                            options=[FormFieldOption(value=v, label=v.title())
                                     for v in ("wedding", "birthday", "corporate", "conference")]),
    "location": FormField(name="location", kind="text", label="City", required=True, placeholder="San Jose"),
    "date": FormField(name="date", kind="text", label="Date", required=True, placeholder="2027-06-12"),
    "guest_count": FormField(name="guests", kind="number", label="Guests", required=True, placeholder="150"),
    "budget": FormField(name="budget", kind="number", label="Budget (USD)", required=True, placeholder="35000"),
    "theme": FormField(name="theme", kind="text", label="Theme (optional)", placeholder="romantic garden"),
}


def inspiration_form_card() -> FormCardPayload:
    return FormCardPayload(
        title="Add an inspiration photo",
        fields=[FormField(name="image_url", kind="text", label="Photo link", required=True,
                          placeholder="https://... (image, Pinterest pin, venue page)"),
                FormField(name="note", kind="text", label="What do you like about it? (optional)",
                          placeholder="the soft pink flowers")],
        submit_cta=CtaAction(label="Analyze photo", selection={"action": "add_inspiration"}, primary=True))


def event_form_card(brief: EventBrief | None = None) -> FormCardPayload:
    """Event details form. For an existing brief, only the missing fields are asked."""
    if brief is None:
        fields = list(EVENT_FORM_FIELDS.values())
        title = "Plan a new event"
    else:
        fields = [EVENT_FORM_FIELDS[f] for f in brief.missing_fields() if f in EVENT_FORM_FIELDS]
        fields = fields or [EVENT_FORM_FIELDS["date"]]
        title = "A few more details"
    return FormCardPayload(title=title, fields=fields,
                           submit_cta=CtaAction(label="Save details", selection={"action": "create_event"},
                                                primary=True))


def form_to_text(values: dict) -> str:
    """Turn submitted form values into a sentence the Event Understanding parser handles."""
    parts = []
    theme = str(values.get("theme") or "").strip()
    etype = str(values.get("event_type") or "").strip()
    if etype or theme:
        parts.append(f"a {theme + ' ' if theme else ''}{etype or 'event'}")
    if values.get("location"):
        parts.append(f"in {str(values['location']).strip().title()}")
    if values.get("date"):
        parts.append(f"on {str(values['date']).strip()}")
    if values.get("guests") not in (None, ""):
        parts.append(f"for {int(float(values['guests']))} guests")
    if values.get("budget") not in (None, ""):
        parts.append(f"with a budget of ${float(values['budget']):,.0f}")
    return "I want to plan " + " ".join(parts) + "." if parts else ""


# --------------------------------------------------------------- inspiration
def inspiration_text(r: InspirationResult, brief: EventBrief | None = None) -> str:
    if r.profile is None:
        return f"## Inspiration\n{r.message}" + (f"\n\n_({r.degraded_reason})_" if r.degraded_reason else "")
    p = r.profile
    label = {"sample": "SAMPLE PROFILE (demo, not from a real image)", "llm": "from your description (ASI1 LLM)",
             "rule_based": "from your description (keyword analysis)", "vision_llm": "from your image (vision model)"}
    out = [f"## Inspiration profile - {label.get(p.analysis_mode, p.analysis_mode)}"]
    for name, vals in (("Style", p.style_keywords), ("Colors", p.colors), ("Flowers", p.flowers),
                       ("Decor", p.decor_elements), ("Venue aesthetic", p.venue_aesthetic)):
        if vals:
            out.append(f"- **{name}:** {', '.join(vals)}")
    if p.mood:
        out.append(f"- **Mood:** {p.mood}")
    hints = {k: v for k, v in p.vendor_hints.items() if v}
    if hints:
        out.append("\nShared with vendor discovery & ranking: " + "; ".join(f"{k}: {', '.join(v)}" for k, v in hints.items()))
    if r.brief_updates and brief is not None:
        filled = {"color_palette": f"colors: {', '.join(brief.color_palette)}", "theme": f"theme: {brief.theme}"}
        out.append("\nAdded to your event brief: " + "; ".join(filled[f] for f in r.brief_updates if f in filled))
    for n in p.notes:
        if n.startswith(("Could not read", "Only the first")):
            out.append(f"_Note: {n}_")
    if brief is not None and brief.missing_fields():
        out.append("\n### Now tell me about the event\n" + "\n".join(f"- {FIELD_QUESTIONS[f]}" for f in brief.missing_fields()))
        out.append("You can attach more photos at any time.")
    else:
        out.append("\nNext: `find vendors`")
    return "\n".join(out)


# ----------------------------------------------------------------- discovery
def _vendor_line(v: Vendor, selected: bool, skipped: str | None = None) -> str:
    bits = [f"**{v.name}**" + (" (selected)" if selected else "")]
    if v.rating is not None:
        bits.append(f"{v.rating}★ ({v.rating_count or 0})")
    if v.price_estimate is not None:
        bits.append(f"{usd(v.price_estimate)} [{v.price_basis.value}]")
    bits.append(v.provenance_label())
    line = " - ".join(bits)
    if v.excluded_reason:
        line += f" - EXCLUDED: {v.excluded_reason}"
    elif skipped and not selected:
        line += f" - not selected (conflict: {skipped})"
    extras = [x for x in (v.address, v.website, v.phone) if x]
    if extras and v.source.value == "google_places":
        line += "\n    " + " | ".join(extras)
    return f"- {line}"


def _discovery_full_text(o: DiscoveryOutcome, limit: int = 4) -> str:
    r = o.result
    out = ["## Vendor shortlist"]
    sources = set(r.source_used.values())
    if sources == {"demo"}:
        out.append("_Source: DEMO DATA - fictional businesses, simulated prices/policies._")
    elif "demo" in sources:
        out.append("_Source: mixed - LIVE Google Places for some categories, DEMO data for others._")
    else:
        out.append("_Source: LIVE Google Places results. Prices are EventOS estimates, availability unverified._")
    for cat, vendors in r.vendors.items():
        sel = o.selections.get(cat)
        out.append(f"\n### {_title(cat)}")
        if not vendors:
            out.append("- none found")
        shown = [v for v in vendors if not v.excluded_reason][:limit] + [v for v in vendors if v.excluded_reason]
        for v in shown:
            out.append(_vendor_line(v, sel is not None and sel.vendor_id == v.vendor_id, o.skipped.get(v.vendor_id)))
    for n in r.notes:
        out.append(f"\n_Note: {n}_")
    out.append("\nNext: `check compatibility`, `select <vendor name>`, or `budget`")
    return "\n".join(out)


def _source_line(o: DiscoveryOutcome) -> str:
    sources = set(o.result.source_used.values())
    if sources == {"demo"}:
        return "_Source: DEMO DATA (fictional businesses, simulated prices/policies)._"
    if "demo" in sources:
        return "_Source: mixed (LIVE Google Places + DEMO data)._"
    return "_Source: LIVE Google Places. Prices are EventOS estimates; availability unverified._"


def discovery_text(o: DiscoveryOutcome, compact: bool = False) -> str:
    """Full vendor list, or (when cards show the list) a short summary to limit scrolling."""
    if not compact:
        return _discovery_full_text(o)
    r = o.result
    out = ["## Vendor shortlist", _source_line(o)]
    for cat, vendors in r.vendors.items():
        sel = o.selections.get(cat)
        options = sum(1 for v in vendors if not v.excluded_reason)
        pick = f"**{sel.name}**" if sel else "none"
        out.append(f"- {_title(cat)}: {pick} · {options} option{'s' * (options != 1)}")
    excluded = [v for vs in r.vendors.values() for v in vs if v.excluded_reason]
    if excluded:
        out.append("Excluded: " + "; ".join(f"{v.name} ({v.excluded_reason})" for v in excluded))
    skipped = [(v, o.skipped[v.vendor_id]) for vs in r.vendors.values() for v in vs if v.vendor_id in o.skipped]
    if skipped:
        out.append("Not picked: " + "; ".join(f"{v.name} ({why.split('.')[0]})" for v, why in skipped))
    for n in r.notes:
        out.append(f"_Note: {n}_")
    out.append("Browse the cards and tap **Select** to change a vendor.")
    return "\n".join(out)


def vendor_carousels(o: DiscoveryOutcome, limit: int = 6) -> list[CarouselCardPayload]:
    """One carousel per category. Images only for live Google vendors (with Google attribution)."""
    cards = []
    for cat, vendors in o.result.vendors.items():
        sel = o.selections.get(cat)
        items = []
        for v in [v for v in vendors if not v.excluded_reason][:limit]:
            selected = sel is not None and sel.vendor_id == v.vendor_id
            badges = []
            if selected:
                badges.append(CarouselBadge(label="Selected", variant="success"))
            if v.rating is not None:
                badges.append(CarouselBadge(label=f"{v.rating}★ ({v.rating_count or 0})", variant="info"))
            badges.append(CarouselBadge(label="LIVE" if v.source.value == "google_places" else "DEMO",
                                        variant="info" if v.source.value == "google_places" else "warning"))
            details = []
            if v.vendor_id in o.skipped:
                details.append("Conflict: " + o.skipped[v.vendor_id].split(".")[0])
            elif v.ranking_reasons:
                details.append(", ".join(v.ranking_reasons[:2]))
            if v.image_url and v.image_attribution:
                details.append(f"Photo: {v.image_attribution} / Google")
            items.append(CarouselItem(
                id=v.vendor_id,
                image=v.image_url,
                title=v.name,
                subtitle=f"{usd(v.price_estimate)} · {v.price_basis.value}" if v.price_estimate is not None else None,
                badges=badges,
                secondary_text=" · ".join(details) or None,
                primary_cta=CtaAction(label="Selected" if selected else "Select",
                                      selection={"action": "select", "vendor_id": v.vendor_id},
                                      primary=not selected),
            ))
        if items:
            cards.append(CarouselCardPayload(title=_title(cat), subtitle=f"{len(items)} options", items=items))
    return cards


def tasks_summary(r: CoordinationReport) -> str:
    """One-line task overview used inside the full plan (the table lives under `show tasks`)."""
    upcoming = len(r.upcoming)
    parts = [f"**{len(r.tasks)} tasks** created with deadlines"]
    if r.overdue:
        parts.append(f"{len(r.overdue)} overdue")
    if upcoming:
        parts.append(f"{upcoming} due within 30 days")
    if r.conflicts:
        parts.append(f"{len(r.conflicts)} scheduling conflicts")
    return "## Tasks\n" + ", ".join(parts) + ". Say `show tasks` for the list."


# ------------------------------------------------------------- compatibility
CHECK_LABELS = {
    "venue_selected": "Venue not chosen",
    "venue_capacity": "Venue capacity",
    "external_catering": "Outside caterers",
    "catering_capacity": "Caterer headcount",
    "venue_accessibility": "Wheelchair access",
    "dietary": "Dietary menus",
    "kitchen": "Kitchen",
    "venue_curfew": "Venue end time",
    "setup_access": "Setup time",
    "delivery_window": "Delivery times",
    "insurance": "Insurance",
    "photographer_timeline": "Photo coverage",
}
# (question when the venue's info is missing, question when the other vendor's is missing)
ENQUIRY_QUESTIONS: dict[str, tuple[str, str | None]] = {
    "venue_selected": ("Choose a venue so venue checks can run.", None),
    "venue_capacity": ("What is your seated capacity?", None),
    "external_catering": ("Are outside caterers allowed? Any fee?", None),
    "catering_capacity": ("Can you serve {guests} guests?", None),
    "venue_accessibility": ("Step-free access and accessible restrooms?", None),
    "dietary": ("Do you offer {diets} menus?", None),
    "kitchen": ("Is there a kitchen the caterer can use?", "Do you need a venue kitchen?"),
    "venue_curfew": ("What is the latest end time?", None),
    "setup_access": ("How many hours of setup access before the event?", "How many setup hours do you need?"),
    "delivery_window": ("What are your delivery / load-in hours?", "What are your delivery hours?"),
    "insurance": ("Do you require vendor insurance?", "Can you send a certificate of insurance?"),
    "photographer_timeline": ("How many hours of coverage are included?", None),
}


def _check_label(rule: str) -> str:  # used for conflicts
    base = rule_base(rule)
    label = CHECK_LABELS.get(base, base.replace("_", " ").title())
    if base != rule:
        label += f" ({_title(rule[len(base) + 1:]).lower()})"
    return label


def _enquiry(r, guests: int | None, diets: str) -> tuple[str, str, str, str]:
    """Return (label, target, question, category) for a NEEDS_VERIFICATION result."""
    base = rule_base(r.rule)
    label = CHECK_LABELS.get(base, base.replace("_", " ").title())
    category = _title(r.rule[len(base) + 1:]).lower() if base != r.rule else ""
    if base == "venue_selected":
        return label, "", ENQUIRY_QUESTIONS[base][0], category
    target = r.evidence.split(":", 1)[0] if ":" in r.evidence else (r.vendor_names[0] if r.vendor_names else "vendor")
    venue_q, vendor_q = ENQUIRY_QUESTIONS.get(base, (r.follow_up or r.explanation, None))
    asking_other = vendor_q is not None and len(r.vendor_names) > 1 and target == r.vendor_names[1]
    question = (vendor_q if asking_other else venue_q).format(
        guests=guests or "all your", diets=diets or "the required")
    return label, target, question, category


def compatibility_text(o: CompatibilityOutcome) -> str:
    guests = o.brief.guest_count if o.brief else None
    diets = ", ".join(o.brief.dietary_requirements) if o.brief else ""
    ranked = sorted(o.results, key=lambda r: rule_priority(r.rule))
    conflicts = [r for r in ranked if r.status == CompatibilityStatus.CONFLICT]
    verify = [r for r in ranked if r.status == CompatibilityStatus.NEEDS_VERIFICATION]
    clear = [r for r in ranked if r.status == CompatibilityStatus.COMPATIBLE]

    plural = "s" if len(conflicts) != 1 else ""
    out = ["## Detailed Enquiry Required",
           f"**{len(conflicts)} conflict{plural} · {len(verify)} to verify · {len(clear)} clear**"]
    if o.prerequisites_run:
        out.append(f"_Found vendors first ({', '.join(o.prerequisites_run)})._")

    if conflicts:
        out.append("\n### Fix first")
        for i, r in enumerate(conflicts, 1):
            fix = f" → {r.follow_up}" if r.follow_up else ""
            out.append(f"{i}. **{_check_label(r.rule)}**: {r.explanation}{fix}")

    if verify:
        # Same question to the same vendor is asked once; categories are merged.
        merged: dict[tuple[str, str], list] = {}
        for r in verify:
            label, target, question, category = _enquiry(r, guests, diets)
            entry = merged.setdefault((target, question), [label, []])
            if category:
                entry[1].append(category)
        out.append("\n### Ask vendors (most important first)")
        for i, ((target, question), (label, cats)) in enumerate(merged.items(), 1):
            scope = f" ({', '.join(cats)})" if cats else ""
            who = f"ask {target}: " if target else ""
            out.append(f"{i}. **{label}**{scope}: {who}{question}")

    if clear:
        counts: dict[str, int] = {}
        for r in clear:
            label = CHECK_LABELS.get(rule_base(r.rule), r.rule)
            counts[label] = counts.get(label, 0) + 1
        items = ", ".join(f"{k} (x{n})" if n > 1 else k for k, n in counts.items())
        out.append(f"\n**All clear:** {items}")

    extras = [r for r in o.results if r.extra_cost and r.status == CompatibilityStatus.COMPATIBLE]
    if extras:
        out.append("**Extra costs:** " + ", ".join(
            f"{usd(r.extra_cost)} {r.cost_label} ({r.vendor_names[0]})" for r in extras) + ", added to budget")

    footer = []
    sources = sorted({v.provenance_label() for v in o.selections.values()})
    if sources:
        footer.append("Based on " + " + ".join(sources))
    if any(rule_base(r.rule) in ("venue_curfew", "photographer_timeline") for r in o.results):
        footer.append("times assume a 16:00-23:00 reception")
    if footer:
        out.append(f"\n_{'; '.join(footer)}._")
    out.append("Next: `budget`")
    return "\n".join(out)


# -------------------------------------------------------------------- budget
def budget_text(b: BudgetReport) -> str:
    out = [f"## Budget - {usd(b.total_budget)} {b.currency}",
           "| Category | Allocated | Vendor | Planned cost | Basis | Variance |",
           "|---|---|---|---|---|---|"]
    for line in b.lines:
        extras = "".join(f" + {usd(v)} {k}" for k, v in line.extras.items())
        out.append(f"| {_title(line.category)} | {usd(line.allocated)} | {line.vendor_name or '-'} | "
                   f"{usd(line.total)}{' (incl.' + extras + ')' if extras else ''} | {line.basis} | {usd(line.variance)} |")
    for cat in ("contingency", "other"):
        out.append(f"| {cat.title()} reserve | {usd(b.allocations[cat])} | - | - | reserved | - |")
    out.append("")
    out.append(f"- **Planned vendor total:** {usd(b.planned_vendor_total)}")
    out.append(f"- **Remaining budget:** {usd(b.remaining)}")
    if b.deposits_due:
        out.append(f"- **Deposits due:** {usd(b.deposits_due)} (paid: {usd(b.deposits_paid)})")
    if b.over_budget:
        out.append(f"- **OVER BUDGET by {usd(-b.remaining)}.**")
    elif b.reserves_at_risk:
        out.append("- Warning: vendor costs are eating into the contingency/other reserves.")
    over = [line for line in b.lines if line.over]
    if over:
        out.append("- Over allocation: " + ", ".join(f"{_title(line.category)} ({usd(-line.variance)})" for line in over))
    if b.alternatives:
        out.append("\n### Cheaper conflict-free combinations")
        for i, a in enumerate(b.alternatives, 1):
            names = ", ".join(f"{_title(c)}: {n}" for c, n in a.vendor_names.items())
            tag = "within budget" if a.within_budget else "still over budget"
            out.append(f"{i}. {usd(a.total)} (saves {usd(a.savings)}, {tag}, "
                       f"{a.unverified_checks} checks still need verification) - {names}")
    out.append("\n_All figures are computed deterministically from stored quotes/estimates; "
               "simulated and estimated amounts are labeled in the Basis column._")
    out.append("\nNext: `compare catering quotes`, `negotiate catering`, or `select <vendor>`")
    return "\n".join(out)


def budget_card(b: BudgetReport) -> DetailCardPayload:
    worst = max(b.lines, key=lambda line: line.total - line.allocated)
    return DetailCardPayload(
        title=f"Budget {usd(b.total_budget)}",
        summary_rows=[DetailSummaryRow(label="Planned", value=usd(b.planned_vendor_total)),
                      DetailSummaryRow(label="Remaining", value=usd(b.remaining)),
                      DetailSummaryRow(label="Status", value="Over budget" if b.over_budget else "Within budget")],
        ctas=[CtaAction(label=f"Negotiate {worst.category}", selection={"action": "negotiate", "category": worst.category},
                        primary=True)],
    )


# ---------------------------------------------------------------- quotations
def quotes_loaded_text(quotes: list[Quotation]) -> str:
    if not quotes:
        return "Sample quotes are already loaded (or no DEMO vendors are on file to attach them to)."
    out = [f"## Loaded {len(quotes)} SIMULATED sample quotations (demo data, not real offers)"]
    for q in quotes:
        miss = f" - missing: {', '.join(q.missing_fields)}" if q.missing_fields else ""
        out.append(f"- {_title(q.category.value)}: {q.vendor_name}{miss}")
    out.append("\nNext: `compare catering quotes` (or venue / photography / decor), or `budget`")
    return "\n".join(out)


def quote_added_text(q: Quotation) -> str:
    out = [f"## Quote recorded for {q.vendor_name}", f"_Source: {q.source}; basis: {q.price_basis.value}_"]
    if q.missing_fields:
        out.append("Missing information: " + ", ".join(q.missing_fields))
    return "\n".join(out)


def comparison_text(c: QuoteComparison) -> str:
    out = [f"## {_title(c.category)} quotation comparison"]
    for a in c.assessments:
        q, bd = a.quote, a.breakdown
        tags = []
        if q.quote_id == c.recommended_quote_id:
            tags.append("BEST VALUE")
        if q.quote_id == c.cheapest_quote_id:
            tags.append("CHEAPEST")
        out.append(f"\n### {q.vendor_name}{' - ' + ', '.join(tags) if tags else ''}")
        out.append(f"- Total: **{usd(bd.total)}** (base {usd(bd.base)}, service {usd(bd.service_charge)}, "
                   f"tax {usd(bd.tax)}" + "".join(f", {k} {usd(v)}" for k, v in bd.fees.items()) + ")")
        out.append(f"- Basis: {q.price_basis.value} ({q.status.value}); compatibility: {a.compatibility}; "
                   f"value score {a.value_score}/100")
        if q.included_services:
            out.append(f"- Includes: {', '.join(q.included_services)}")
        if bd.deposit is not None:
            out.append(f"- Deposit: {usd(bd.deposit)}; remaining after deposit {usd(bd.total - bd.deposit)}")
        if q.cancellation_terms:
            out.append(f"- Cancellation: {q.cancellation_terms}")
        for n in a.notes:
            out.append(f"- {n}")
    out.append(f"\n**Assessment:** {c.explanation}")
    for d in c.differences:
        out.append(f"- {d}")
    out.append("\nNext: `negotiate " + c.category + "` or `book " + c.category + "`")
    return "\n".join(out)


# --------------------------------------------------------------- negotiation
def negotiation_text(o: NegotiationOutcome) -> str:
    n = o.negotiation
    out = [f"## Draft {n.kind} for {n.vendor_name}"]
    if o.current_total != "n/a":
        out.append(f"Current quote total: ${o.current_total}; target: {usd(n.target_price)} ({o.rationale})")
    else:
        out.append(o.rationale)
    out.append("```\n" + n.message + "\n```")
    out.append(approval_text(o.approval))
    return "\n\n".join(out)


# ------------------------------------------------------------------ approvals
def approval_text(a: Approval) -> str:
    lines = [f"### Approval needed - `{a.approval_id}`", f"**{a.summary}**"]
    lines += [f"- {d}" for d in a.details]
    lines.append(f"\nReply `approve {a.approval_id}` or `reject {a.approval_id}`. Nothing happens until you approve.")
    return "\n".join(lines)


def approval_card(a: Approval) -> ReviewCardPayload:
    rows = [ReviewSummaryRow(label="Action", value=a.summary)]
    rows += [ReviewSummaryRow(label=f"Detail {i}", value=d) for i, d in enumerate(a.details[:4], 1)]
    return ReviewCardPayload(
        title=f"Approval {a.approval_id}",
        summary_rows=rows,
        approve_cta=CtaAction(label="Approve", selection={"action": "approve", "approval_id": a.approval_id}, primary=True),
        reject_cta=CtaAction(label="Reject", selection={"action": "reject", "approval_id": a.approval_id}),
    )


def decision_text(d: DecisionOutcome) -> str:
    head = f"## {'Approved' if d.applied else 'Rejected'}: {d.approval.summary} (`{d.approval.approval_id}`)"
    return head + "\n" + "\n".join(f"- {m}" for m in d.messages)


# ------------------------------------------------------------------- tasks
def tasks_text(r: CoordinationReport) -> str:
    out = ["## Event tasks", "| Task | Due | Status | Depends on |", "|---|---|---|---|"]
    for t in sorted(r.tasks, key=lambda t: (t.due_date is None, t.due_date)):
        out.append(f"| {t.title} (`{t.key}`) | {t.due_date or '-'} | {t.status.value} | "
                   f"{', '.join(t.depends_on) or '-'} |")
    if r.overdue:
        out.append("\n**Overdue:** " + ", ".join(t.title for t in r.overdue))
    if r.upcoming:
        out.append("**Due within 30 days:** " + ", ".join(f"{t.title} ({t.due_date})" for t in r.upcoming))
    ready = [t for t in r.ready if t.status.value == "pending"]
    if ready:
        out.append("**Ready to start:** " + ", ".join(t.title for t in ready[:5]))
    if r.blocked:
        out.append("**Blocked:** " + "; ".join(f"{t.title} (waiting on {', '.join(d)})" for t, d in r.blocked[:5]))
    if r.conflicts:
        out.append("**Scheduling conflicts:**\n" + "\n".join(f"- {c}" for c in r.conflicts))
    out.append("\nMark progress with `done <task key>`.")
    return "\n".join(out)


# ---------------------------------------------------------------- contingency
def contingency_text(plan: ReplacementPlan, approval: Approval | None) -> str:
    c = plan.cancellation
    out = [f"## SIMULATED cancellation: {c.vendor_name} ({c.category})",
           f"_{c.reason}_",
           "### What EventOS did (using the shared event record)"]
    out += [f"- {s}" for s in plan.steps]
    out.append("\n### Candidates")
    for a in plan.candidates:
        mark = STATUS_MARK[a.status]
        out.append(f"- [{mark}] **{a.vendor.name}** - {usd(a.cost)} ({a.cost_basis}), "
                   f"{'+' if a.cost_delta >= 0 else '-'}{usd(abs(a.cost_delta))} vs cancelled vendor; "
                   f"availability: {a.availability}")
        for reason in a.reasons[:3]:
            out.append(f"    - {reason}")
    if plan.chosen:
        out.append(f"\n**Recommended replacement:** {plan.chosen.vendor.name}")
    if plan.budget_before and plan.budget_after:
        out.append(f"- Budget: planned {usd(plan.budget_before.planned_vendor_total)} -> "
                   f"{usd(plan.budget_after.planned_vendor_total)}; remaining {usd(plan.budget_after.remaining)}")
        if plan.budget_after.over_budget:
            out.append(f"- **Warning:** the replacement puts the plan over budget by {usd(-plan.budget_after.remaining)}. "
                       f"Options: use the contingency reserve, negotiate with the new caterer, or say `budget` "
                       f"for cheaper conflict-free combinations.")
    if plan.affected_tasks:
        out.append("- Affected tasks: " + ", ".join(t.title for t in plan.affected_tasks))
    if approval:
        out.append("\n" + approval_text(approval))
    else:
        out.append("\nNo compatible replacement was found in the shortlist. Try `find vendors` with live search.")
    return "\n".join(out)


def contingency_card(plan: ReplacementPlan, approval: Approval | None) -> ReviewCardPayload | None:
    return approval_card(approval) if approval else None


# -------------------------------------------------------------------- status
def status_text(s: EventStatusSummary) -> str:
    ctx = s.ctx
    out = ["## Event status", brief_text(ctx.brief)]
    sel = ctx.selected_vendors()
    if sel:
        out.append("### Selected vendors\n" + "\n".join(
            f"- {_title(c)}: {v.name} [{v.provenance_label()}]" for c, v in sel.items()))
    if ctx.bookings:
        out.append("### Bookings\n" + "\n".join(f"- {b.vendor_name} ({b.category}): {b.status.value}" for b in ctx.bookings))
    if ctx.pending_approvals:
        out.append("### Pending approvals\n" + "\n".join(f"- `{a.approval_id}` {a.summary}" for a in ctx.pending_approvals))
    if s.open_cancellations:
        out.append("### Open cancellations\n" + "\n".join(f"- {c.vendor_name} ({c.status.value})" for c in s.open_cancellations))
    if s.budget:
        out.append(f"### Budget\nPlanned {usd(Decimal(s.budget['planned_vendor_total']))}, remaining "
                   f"{usd(Decimal(s.budget['remaining']))}")
    done = sum(1 for t in ctx.tasks if t.status.value == "done")
    if ctx.tasks:
        out.append(f"### Tasks\n{done}/{len(ctx.tasks)} done")
    out.append(f"\n_{s.runs} module runs recorded ({s.failed_runs} failed). Say `history` for the execution log._")
    return "\n\n".join(out)


def history_text(runs) -> str:
    out = ["## Execution history (agent_runs)", "| Module | Action | Status | Attempts | ms | Note |", "|---|---|---|---|---|---|"]
    for r in runs[-25:]:
        out.append(f"| {r.module} | {r.action} | {r.status.value} | {r.attempts} | {r.duration_ms} | {r.error or ''} |")
    return "\n".join(out)


HELP_TEXT = """## EventOS - your event planning operating system
Describe your event to begin, or paste links to inspiration photos (decor, flowers, venues, colors). For example:
> I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000 on June 12, 2027.

Then you can say:
- `plan everything` - vendors + compatibility + budget + tasks in one pass
- ask for inspiration in your own words (e.g. `show me ideas for an indian wedding`): browse photos, More like this, build a mood board
- paste a photo link (image or Pinterest/venue page), or `inspiration: <describe the look>`
- `find vendors` (add `live` or `demo`), `select <vendor>`
- `check compatibility`, `budget`
- `load sample quotes`, `compare catering quotes`, `quote from <vendor>: <paste quote>`
- `negotiate catering`, `book venue`, `approve <id>` / `reject <id>`
- `show tasks`, `done <task key>`
- `simulate caterer cancellation`
- `status`, `history`, `new event`, `use sample event`

EventOS never books, pays or emails anyone without your explicit approval, and labels all demo/simulated data."""


# --------------------------------------------------------- inspiration studio
def _provider_line(provider: str) -> str:
    if provider == "pixabay":
        return "_Images from Pixabay (Pixabay Content License)._"
    return "_Images from Openverse (Creative Commons; licenses vary per image). Add PIXABAY_API_KEY to use Pixabay._"


def _studio_image_line(i: int, img, saved: bool) -> str:
    by = f" by {img.photographer}" if img.photographer else ""
    mark = " (saved)" if saved else ""
    return f"{i}. **{img.title()}**{mark}{by} · [source]({img.source_url})"


def studio_round_text(r, compact: bool) -> str:
    rnd, board = r.round, r.board
    head = {"search": f"Results for **{rnd.query}**",
            "explore": ("Of course! Let's discover the aesthetic you love. Here are different inspiration ideas; "
                        "select any image to explore more like it, and keep going until you find your style."
                        if rnd.round_no == 1 else "Here are more looks to compare."),
            "continue": f"More results for **{rnd.query}**",
            "more_like_this": f"More like **{rnd.reference_image.title() if rnd.reference_image else 'your pick'}**",
            "different_direction": "A different direction"}[rnd.mode.value]
    out = [f"## Inspiration Studio · round {rnd.round_no}", head]
    a = rnd.reference_attributes
    if a and rnd.mode.value != "search":
        seen = ", ".join((a.colors[:2] + a.flowers[:1] + a.decor_style[:1] + a.venue[:1]) or a.aesthetic[:2])
        how = "seen by the vision model" if a.source == "vision" else "from image tags only (no visual analysis)"
        out.append(f"Based on: {seen} ({how})")
    if rnd.variation:
        out.append(f"Changed {rnd.variation}")
    for n in rnd.notes + r.notes:
        out.append(f"_Note: {n}_")
    if not compact:
        out.append("")
        out += [_studio_image_line(i, img, board.has(img.key)) for i, img in enumerate(rnd.results, 1)]
        out.append("\nSay `add 2`, `more like 2`, `different 2`, `continue`, `undo`, `view mood board` "
                   "or `finish mood board`.")
    else:
        out.append("Tap **Select** on an image (or type `open 2`), then **More like this** (`more like 2`) or "
                   "**Add to mood board** (`add 2`). Type `continue` for more, `finish mood board` when done.")
    out.append(f"Mood board: {len(board.selected_images)} saved")
    out.append(_provider_line(rnd.provider))
    return "\n".join(out)


def studio_round_cards(r) -> list:
    rnd, board = r.round, r.board
    items = []
    for img in rnd.results:
        badges = []
        if img.key == board.current_reference_key:
            badges.append(CarouselBadge(label="Selected", variant="info"))
        if board.has(img.key):
            badges.append(CarouselBadge(label="In mood board", variant="success"))
        items.append(CarouselItem(
            id=img.key, image=img.preview_url or None, title=img.title(),
            subtitle=f"by {img.photographer} · {'Pixabay' if img.provider == 'pixabay' else 'Openverse'}"
            if img.photographer else ("Pixabay" if img.provider == "pixabay" else "Openverse"),
            badges=badges or None, secondary_text=", ".join(img.tags[:5]) or None,
            primary_cta=CtaAction(label="Selected" if img.key == board.current_reference_key else "Select",
                                  selection={"action": "studio_view", "image": img.key}, primary=True)))
    carousel = CarouselCardPayload(title=f"Round {rnd.round_no}", subtitle=rnd.query[:60], items=items)
    return [carousel, studio_controls_card(board, rnd.round_no)]


def studio_search_form() -> FormCardPayload:
    return FormCardPayload(title="Find inspiration", fields=[FormField(
        name="query", kind="text", label="Describe the look", required=True,
        placeholder="elegant indian garden wedding")],
        submit_cta=CtaAction(label="Search", selection={"action": "studio_search"}, primary=True))


def studio_controls_card(board, round_no: int | None) -> CustomCardPayload:
    n = len(board.selected_images)
    buttons = [ButtonNode(type="button", label=f"View mood board ({n})", action=ButtonAction(
        selection={"action": "studio_board"}))]
    if n:
        buttons.append(ButtonNode(type="button", label="Finish mood board", primary=True,
                                  action=ButtonAction(selection={"action": "studio_finish"})))
    if round_no:
        buttons.append(ButtonNode(type="button", label="Continue browsing", action=ButtonAction(
            selection={"action": "studio_continue"})))
    if round_no and round_no > 1:
        buttons.append(ButtonNode(type="button", label="Undo", action=ButtonAction(
            selection={"action": "studio_round", "round_no": round_no - 1})))
    buttons.append(ButtonNode(type="button", label="New search", action=ButtonAction(
        selection={"action": "studio_new"})))
    return CustomCardPayload(root=SectionNode(type="section", title="Inspiration Studio",
                                              children=[GroupNode(type="group", direction="row", gap=8,
                                                                  children=buttons)]))


def studio_detail_text(r) -> str:
    img, board = r.focus, r.board
    saved = board.has(img.key)
    lines = [f"## {img.title()}", f"Tags: {', '.join(img.tags[:8]) or '-'}"]
    if img.photographer:
        lines.append(f"By {img.photographer} · [view on {img.provider.title()}]({img.source_url})")
    if img.license:
        lines.append(f"License: {img.license}")
    if r.message:
        lines.append(f"**{r.message}**")
    lines.append(f"\n{'In your mood board.' if saved else 'Not saved yet.'} Mood board: {len(board.selected_images)} saved")
    return "\n".join(lines)


def studio_detail_card(r) -> DetailCardPayload:
    img, board = r.focus, r.board
    saved = board.has(img.key)
    rows = [DetailSummaryRow(label="Tags", value=", ".join(img.tags[:6]) or "-")]
    if img.photographer:
        rows.append(DetailSummaryRow(label="Photo", value=f"{img.photographer} / {img.provider.title()}"))
    if img.license:
        rows.append(DetailSummaryRow(label="License", value=img.license))
    toggle = (CtaAction(label="Remove from mood board", selection={"action": "studio_remove", "image": img.key})
              if saved else
              CtaAction(label="Add to mood board", selection={"action": "studio_add", "image": img.key}, primary=True))
    return DetailCardPayload(title=img.title(), hero_image=img.preview_url or None, summary_rows=rows, ctas=[
        toggle,
        CtaAction(label="More like this", selection={"action": "studio_more", "image": img.key}),
        CtaAction(label="Different direction", selection={"action": "studio_direction", "image": img.key}),
        CtaAction(label="Back to results", selection={"action": "studio_round"}),
    ])


def studio_board_text(r, compact: bool) -> str:
    board = r.board
    out = [f"## Your mood board · {len(board.selected_images)} image{'s' * (len(board.selected_images) != 1)}"]
    if r.message:
        out.append(f"**{r.message}**")
    if not board.selected_images:
        out.append("Nothing saved yet. Open an image and tap **Add to mood board**.")
        return "\n".join(out)
    if not compact:
        out += [_studio_image_line(i, img, False) for i, img in enumerate(board.selected_images, 1)]
        out.append("\nSay `remove 2`, `back` or `finish mood board`.")
    else:
        out.append("Tap **Remove** to drop an image, or **Finish mood board** to analyze it.")
    if board.style_profile:
        out.append(f"Last analysis: {board.style_profile.theme or 'n/a'} (board changed since then)"
                   if board.style_profile.board_signature != board.signature()
                   else f"Analyzed: {board.style_profile.theme or 'n/a'}")
    return "\n".join(out)


def studio_board_cards(r) -> list:
    board = r.board
    if not board.selected_images:
        return [studio_controls_card(board, board.current_round_no)]
    items = [CarouselItem(id=img.key, image=img.preview_url or None, title=img.title(),
                          subtitle=f"by {img.photographer}" if img.photographer else None,
                          secondary_text=f"found via: {img.discovery_query}"[:80] if img.discovery_query else None,
                          primary_cta=CtaAction(label="Remove", selection={"action": "studio_remove", "image": img.key}))
             for img in board.selected_images]
    return [CarouselCardPayload(title="Mood board", subtitle=f"{len(items)} saved", items=items),
            CustomCardPayload(root=SectionNode(type="section", title="Your mood board", children=[GroupNode(
                type="group", direction="row", gap=8, children=[
                    ButtonNode(type="button", label="Continue exploring",
                               action=ButtonAction(selection={"action": "studio_round"})),
                    ButtonNode(type="button", label="Finish mood board", primary=True,
                               action=ButtonAction(selection={"action": "studio_finish"}))])]))]


def studio_finish_text(r, brief) -> str:
    p = r.profile
    n = len(p.analyzed_image_keys)
    mode = (f"Analyzed {n} image{'s' * (n != 1)} together with the ASI:One vision model"
            if p.analysis_mode == "vision" else "**Built from image tags only - the images were not visually analyzed**")
    event_word = brief.event_type.value if brief.event_type else "event"
    out = [f"# Your {event_word} aesthetic: {p.theme or 'Mood board analysis'}", f"_{mode}._",
           style_summary(p, event_word)]
    if p.overall_aesthetic:
        out.append(f"_{p.overall_aesthetic}_")
    rows = [("Colors", p.color_palette), ("Flowers", p.flowers), ("Decor", p.decor_elements),
            ("Venue", p.venue_preferences), ("Tables", p.table_settings), ("Stage & entrance", p.stage_and_entrance),
            ("Architecture", p.architecture), ("Common threads", p.common_patterns)]
    out += [f"- **{k}:** {', '.join(v)}" for k, v in rows if v]
    if p.lighting:
        out.append(f"- **Lighting:** {p.lighting}")
    if p.recommendations:
        out.append("\n### Design suggestions\n" + "\n".join(f"- {x}" for x in p.recommendations))
    if p.conflicts:
        out.append("### Mixed signals\n" + "\n".join(f"- {x}" for x in p.conflicts))
    if p.uncertainties:
        out.append("_Not clear from the images: " + "; ".join(p.uncertainties) + "_")
    if p.corrections:
        out.append("_Your corrections: " + "; ".join(p.corrections) + "_")
    for note in r.notes:
        out.append(f"_Note: {note}_")
    if r.message:
        out.append(f"**{r.message}**")
    out.append("_Not quite right? Type e.g. `refine colors: emerald, gold` or `refine: more royal, less rustic`._")
    return "\n".join(out)


def style_confirm_card(p) -> ReviewCardPayload:
    rows = [ReviewSummaryRow(label="Theme", value=p.theme or "-")]
    if p.color_palette:
        rows.append(ReviewSummaryRow(label="Colors", value=", ".join(p.color_palette[:4])))
    if p.flowers:
        rows.append(ReviewSummaryRow(label="Flowers", value=", ".join(p.flowers[:3])))
    if p.decor_elements:
        rows.append(ReviewSummaryRow(label="Decor", value=", ".join(p.decor_elements[:3])))
    return ReviewCardPayload(title="Is this your style?", summary_rows=rows,
                             approve_cta=CtaAction(label="Looks right - find vendors",
                                                   selection={"action": "studio_confirm"}, primary=True),
                             reject_cta=CtaAction(label="Refine", selection={"action": "studio_refine"}))


def style_refine_form() -> FormCardPayload:
    return FormCardPayload(title="Refine your style", fields=[
        FormField(name="theme", kind="text", label="Theme", placeholder="royal garden"),
        FormField(name="colors", kind="text", label="Colors", placeholder="emerald, gold, ivory"),
        FormField(name="flowers", kind="text", label="Flowers", placeholder="marigolds, roses"),
        FormField(name="decor", kind="text", label="Decor elements", placeholder="floral mandap, candles"),
        FormField(name="notes", kind="text", label="Anything else?", placeholder="more royal, less rustic"),
    ], submit_cta=CtaAction(label="Update style", selection={"action": "studio_refine_submit"}, primary=True))


def design_plan_text(plan, brief) -> str:
    est = plan.estimate
    out = ["# From mood board to vendors", plan.style_summary]
    sources = set(plan.sources.values())
    out.append("_Vendors: LIVE Google Places results; style matches are based only on each vendor's own listing "
               "and website text._" if "google_places" in sources else "_Vendors: DEMO data (fictional)._")
    out.append("\n## Shortlist")
    for cat in DESIGN_CATEGORIES:
        vs = plan.shortlist.get(cat) or []
        if not vs:
            out.append(f"- **{DESIGN_LABELS[cat]}:** none found")
            continue
        top = vs[0]
        bits = [f"**{top.name}**"]
        if top.rating is not None:
            bits.append(f"{top.rating}★ ({top.rating_count or 0})")
        if top.website:
            bits.append(f"[website]({top.website})")
        others = ", ".join(v.name for v in vs[1:])
        out.append(f"- **{DESIGN_LABELS[cat]}:** " + " · ".join(bits) + (f" (also: {others})" if others else ""))
        out.append(f"    Style evidence: {top.style_evidence[0][:180]}")
        if top.also_offers:
            out.append(f"    Also appears under: {', '.join(top.also_offers)}")
    issues = sorted([r for r in plan.compatibility if r.status != CompatibilityStatus.COMPATIBLE],
                    key=lambda r: r.status != CompatibilityStatus.CONFLICT)
    ok = [r for r in plan.compatibility if r.status == CompatibilityStatus.COMPATIBLE]
    out.append(f"\n## Design checks: {sum(r.status == CompatibilityStatus.CONFLICT for r in issues)} conflicts · "
               f"{sum(r.status == CompatibilityStatus.NEEDS_VERIFICATION for r in issues)} to verify · {len(ok)} clear")
    for i, r in enumerate(issues, 1):
        tag = "Fix" if r.status == CompatibilityStatus.CONFLICT else "Verify"
        out.append(f"{i}. **{tag}: {r.rule.replace('_', ' ')}**: {r.explanation}"
                   + (f" → {r.follow_up}" if r.follow_up else ""))
    out.append(f"\n## Decor budget estimate ({est.tier} styling, {est.guests} guests"
               f"{', assumed - tell me your guest count' if est.guests_assumed else ''})")
    out.append("| Item | Estimate |\n|---|---|")
    out += [f"| {line.item} | {usd(line.amount)} |" for line in est.lines]
    out.append(f"| **Total** | **{usd(est.total)}** (range {usd(est.low)}-{usd(est.high)}) |")
    out.append("_EventOS planning benchmarks, not vendor prices. Real quotes will replace these._")
    if est.allocation is None:
        out.append("What's your total budget? I'll check whether this design fits.")
    elif est.over_by and est.over_by > 0:
        out.append(f"**Over the decor allocation ({usd(est.allocation)}) by {usd(est.over_by)}.** Ways to keep the look:")
        running = est.total
        for text, saving in est.alternatives:
            running -= saving
            out.append(f"- {text}: saves ~{usd(saving)} (→ {usd(running)})")
    else:
        out.append(f"Within the decor allocation of {usd(est.allocation)}.")
    for note in plan.notes:
        out.append(f"_Note: {note}_")
    if plan.inquiries:
        out.append(f"\n## Vendor inquiries: {len(plan.inquiries)} drafts (not sent)")
        first = plan.inquiries[0]
        out.append(f"Example to {first.vendor_name}:\n```\n{first.message}\n```")
    if plan.approval:
        out.append(approval_text(plan.approval))
    return "\n".join(out)


def design_plan_cards(plan) -> list:
    cards = []
    for cat in DESIGN_CATEGORIES:
        vs = plan.shortlist.get(cat) or []
        if not vs:
            continue
        items = [CarouselItem(
            id=v.vendor_id, image=v.image_url, title=v.name,
            subtitle=(f"{v.rating}★ ({v.rating_count or 0})" if v.rating is not None else "No rating"),
            badges=[CarouselBadge(label="LIVE" if v.source.value == "google_places" else "DEMO",
                                  variant="info" if v.source.value == "google_places" else "warning")],
            secondary_text=v.style_evidence[0][:110] if v.style_evidence else None,
            primary_cta=CtaAction(label="Select", selection={"action": "select", "vendor_id": v.vendor_id}))
            for v in vs]
        cards.append(CarouselCardPayload(title=DESIGN_LABELS[cat], subtitle=f"{len(items)} matches", items=items))
    if plan.approval:
        cards.append(approval_card(plan.approval))
    return cards


# ------------------------------------------------- requirements & final plan
def _opts(*values: str) -> list[FormFieldOption]:
    return [FormFieldOption(value=v, label=v) for v in values]


def requirements_intro(brief) -> str:
    known = []
    if brief.event_type:
        known.append(brief.event_type.value)
    if brief.date:
        known.append(brief.date.isoformat())
    if brief.location:
        known.append(brief.location)
    if brief.guest_count:
        known.append(f"{brief.guest_count} guests")
    if brief.budget:
        known.append(f"{usd(brief.budget)} budget")
    out = ["## Your inspiration board is ready!",
           "Now let's understand the event details so I can find the right venue and vendors to bring this vision to life."]
    if known:
        out.append("Already noted: " + ", ".join(known) + ". I'll only ask for what's missing.")
    from eventos.core.planning_workflow import PlanningWorkflow
    need = {"event_type": "event type", "date": "date", "location": "city or ZIP", "guest_count": "number of guests",
            "budget": "total budget"}
    missing = [need[m] for m in PlanningWorkflow.missing_requirements(brief)]
    out.append(f"**Please tell me: {', '.join(missing)}.** Fill in the card, or simply type it in one message, e.g. "
               "`June 12, 2027 in San Jose 95112, 150 guests, budget $45,000`. I'll build your full plan right away.")
    return "\n".join(out)


def requirements_form(brief) -> FormCardPayload:
    from eventos.core.planning_workflow import PlanningWorkflow

    missing = set(PlanningWorkflow.missing_requirements(brief))
    fields: list[FormField] = []
    if "event_type" in missing:
        fields.append(FormField(name="event_type", kind="select", label="Event type", required=True,
                                options=_opts("wedding", "birthday", "corporate", "conference", "other")))
    if "date" in missing:
        fields.append(FormField(name="date", kind="text", label="Event date", required=True, placeholder="2027-06-12"))
    if "location" in missing:
        fields.append(FormField(name="location", kind="text", label="City", required=True, placeholder="San Jose"))
    if not brief.zip_code:
        fields.append(FormField(name="zip_code", kind="text", label="ZIP / postal code", placeholder="95112"))
    if "guest_count" in missing:
        fields.append(FormField(name="guests", kind="number", label="Expected guests", required=True, placeholder="150"))
    if "budget" in missing:
        fields.append(FormField(name="budget", kind="number", label="Total budget (USD)", required=True,
                                placeholder="45000"))
    fields += [
        FormField(name="budget_covers", kind="select", label="Budget covers", options=_opts(
            "Everything (venue, catering, decor, other)", "Everything except the venue", "Decor and vendors only")),
        FormField(name="venue_type", kind="select", label="Preferred venue", options=_opts(
            "Any", "Garden / outdoor estate", "Banquet hall", "Hotel ballroom", "Winery", "Barn / rustic", "Beach")),
        FormField(name="indoor_outdoor", kind="select", label="Indoor or outdoor", options=_opts("either", "indoor", "outdoor")),
        FormField(name="venue_budget", kind="number", label="Venue budget (optional)", placeholder="12000"),
        FormField(name="photo_video", kind="select", label="Photo / video", options=_opts(
            "photography", "photography + videography", "none")),
        FormField(name="catering_preferences", kind="text", label="Catering preferences", placeholder="plated dinner, Indian cuisine"),
    ]
    if not brief.dietary_requirements:
        fields.append(FormField(name="dietary", kind="text", label="Dietary needs", placeholder="vegetarian, gluten-free"))
    if not brief.accessibility_requirements:
        fields.append(FormField(name="accessibility", kind="text", label="Accessibility", placeholder="wheelchair access"))
    fields.append(FormField(name="special_requests", kind="text", label="Anything else?", placeholder="live music, late finish"))
    return FormCardPayload(title="Event details", fields=fields,
                           submit_cta=CtaAction(label="Submit details", selection={"action": "requirements_submit"},
                                                primary=True))


def brief_summary_text(brief, theme: str | None, problems: list[str]) -> str:
    rows = [("Event", brief.event_type.value if brief.event_type else "-"),
            ("Date", brief.date.isoformat() if brief.date else "-"),
            ("Location", " ".join(dict.fromkeys(x for x in (brief.location, brief.zip_code) if x)) or "-"),
            ("Guests", str(brief.guest_count) if brief.guest_count else "-"),
            ("Budget", f"{usd(brief.budget)} {brief.currency}" + (f" ({brief.budget_covers})" if brief.budget_covers else "")
             if brief.budget else "-"),
            ("Venue", ", ".join(x for x in (brief.venue_type, brief.indoor_outdoor,
                                            f"venue budget {usd(brief.venue_budget)}" if brief.venue_budget else None) if x) or "-"),
            ("Catering", ", ".join(x for x in (brief.catering_preferences, ", ".join(brief.dietary_requirements)) if x) or "-"),
            ("Photo / video", brief.photo_video or "-"),
            ("Accessibility", ", ".join(brief.accessibility_requirements) or "-"),
            ("Special requests", brief.special_requests or "-"),
            ("Design concept", theme or "-")]
    out = ["## Event brief", *[f"- **{k}:** {v}" for k, v in rows]]
    for p in problems:
        out.append(f"_Couldn't use {p}_")
    from eventos.core.planning_workflow import PlanningWorkflow

    missing = PlanningWorkflow.missing_requirements(brief)
    if missing:
        out.append("\nStill needed: " + ", ".join(m.replace("_", " ") for m in missing) + ".")
    else:
        out.append("\nDoes this look right? Say `confirm` to start planning (venues, vendors, compatibility, budget "
                   "and timeline), or `edit details`.")
    return "\n".join(out)


def brief_confirm_card(brief, theme: str | None) -> ReviewCardPayload:
    rows = [ReviewSummaryRow(label="Event", value=f"{brief.event_type.value if brief.event_type else '-'} on {brief.date or '-'}"),
            ReviewSummaryRow(label="Where", value=" ".join(x for x in (brief.location, brief.zip_code) if x) or "-"),
            ReviewSummaryRow(label="Guests / budget", value=f"{brief.guest_count or '-'} · {usd(brief.budget) if brief.budget else '-'}"),
            ReviewSummaryRow(label="Design", value=theme or "-")]
    return ReviewCardPayload(title="Confirm your event brief", summary_rows=rows,
                             approve_cta=CtaAction(label="Confirm & start planning", selection={"action": "brief_confirm"},
                                                   primary=True),
                             reject_cta=CtaAction(label="Edit details", selection={"action": "brief_edit"}))


def _vendor_reason(v) -> str:
    if v.style_evidence and not v.style_evidence[0].startswith("No style evidence"):
        return v.style_evidence[0][:160]
    if v.ranking_reasons:
        return "; ".join(v.ranking_reasons[:3])
    return "Listing only; no style evidence yet"


def full_plan_text(plan) -> str:
    if plan.cached_text:
        return "_This brief was already planned; here is the same plan (no agents re-run)._\n\n" + plan.cached_text
    b, design, core, budget = plan.brief, plan.design, plan.core, plan.budget
    p = design.profile
    out = [f"# Your {b.event_type.value if b.event_type else 'event'} plan"]
    # 1. overview
    out.append("## 1. Event overview")
    out.append(f"{b.event_type.value.title() if b.event_type else 'Event'} on {b.date} in {b.location}"
               f"{' ' + b.zip_code if b.zip_code and b.zip_code not in (b.location or '') else ''} · {b.guest_count} guests · "
               f"budget {usd(b.budget)}" + (f" · {b.venue_type}" if b.venue_type else ""))
    # 2. mood board & concept
    out.append("## 2. Mood board & design concept")
    out.append(f"**{p.theme or 'Your style'}** ({plan.board_size} saved images, "
               f"{'vision-analyzed' if p.analysis_mode == 'vision' else 'tags only'}). {design.style_summary}")
    # 3. palette & recommendations
    out.append("## 3. Palette & decoration")
    if p.color_palette:
        out.append(f"- **Colors:** {', '.join(p.color_palette[:5])}")
    if p.flowers:
        out.append(f"- **Flowers:** {', '.join(p.flowers[:4])}")
    if p.decor_elements:
        out.append(f"- **Decor:** {', '.join(p.decor_elements[:5])}")
    out += [f"- {r}" for r in p.recommendations[:4]]
    # 4. venues
    out.append("## 4. Recommended venues")
    venues = [v for v in core.discovery.result.vendors.get("venue", []) if v.shortlisted][:3]
    sel = core.discovery.selections.get("venue")
    for v in venues:
        cap = f"capacity {v.policies.max_capacity}" if v.policies.max_capacity else "capacity unverified"
        price = f"{usd(v.price_estimate)} ({v.price_basis.value})" if v.price_estimate is not None else "price unavailable"
        out.append(f"- **{v.name}**{' (proposed)' if sel and sel.vendor_id == v.vendor_id else ''} · "
                   f"{v.rating or '-'}★ · {cap} · {price}" + (f" · [website]({v.website})" if v.website else "")
                   + (f"\n    {v.address}" if v.address else ""))
    if b.venue_budget and budget.venue_cost and budget.venue_cost > b.venue_budget:
        out.append(f"_Proposed venue estimate {usd(budget.venue_cost)} is above your venue budget {usd(b.venue_budget)}._")
    # 5-6. vendors with reasons
    out.append("## 5. Recommended vendors (and why they match)")
    rows = [("Catering", core.discovery.selections.get("catering")),
            ("Photography", core.discovery.selections.get("photography"))]
    if plan.videographers:
        rows.append(("Videography", plan.videographers[0]))
    for cat in DESIGN_CATEGORIES:
        vs = design.shortlist.get(cat) or []
        rows.append((DESIGN_LABELS[cat], vs[0] if vs else None))
    for label, v in rows:
        if v is None:
            out.append(f"- **{label}:** none found")
            continue
        out.append(f"- **{label}: {v.name}** · {v.rating or '-'}★ · {v.provenance_label()}"
                   + (f" · [website]({v.website})" if v.website else ""))
        out.append(f"    Why: {_vendor_reason(v)}")
    # 7. compatibility
    issues = sorted([r for r in plan.compatibility if r.status != CompatibilityStatus.COMPATIBLE],
                    key=lambda r: (r.status != CompatibilityStatus.CONFLICT, rule_priority(r.rule)))
    n_conf = sum(r.status == CompatibilityStatus.CONFLICT for r in issues)
    n_ok = len(plan.compatibility) - len(issues)
    out.append(f"## 6. Compatibility: {n_conf} conflicts · {len(issues) - n_conf} to verify · {n_ok} clear")
    for i, r in enumerate(issues[:8], 1):
        tag = "Fix" if r.status == CompatibilityStatus.CONFLICT else "Verify"
        out.append(f"{i}. **{tag}: {r.rule.replace('_', ' ')}**: {r.explanation}" + (f" → {r.follow_up}" if r.follow_up else ""))
    if len(issues) > 8:
        out.append(f"_+{len(issues) - 8} more; say `check compatibility` for the full list._")
    # 8. budget
    out.append(combined_budget_text(budget, heading="## 7. Budget breakdown"))
    if budget.over_budget and design.estimate.alternatives:
        out.append("Ways to save while keeping the look: " + "; ".join(
            f"{t} (~{usd(s)})" for t, s in design.estimate.alternatives[:3]))
    out.append("_Estimates are EventOS benchmarks or listing-based; only vendor quotes are confirmed prices._")
    # 9. timeline
    out.append("## 8. Timeline & milestones")
    upcoming = sorted([t for t in core.tasks.tasks if t.due_date], key=lambda t: t.due_date)[:8]
    out += [f"- {t.due_date}: {t.title}" for t in upcoming]
    out.append(f"_{len(core.tasks.tasks)} tasks in total; say `show tasks` for dependencies._")
    # 10. next actions
    out.append("## 9. Vendor inquiries")
    if plan.inquiries:
        out.append(f"{len(plan.inquiries)} drafts ready (not sent): " + ", ".join(n.vendor_name for n in plan.inquiries))
    if plan.approval:
        out.append(approval_text(plan.approval))
    out.append("## 10. Next steps")
    out.append("- Approve the inquiries above, or ask for changes: `find cheaper decorators`, `find more venues`, "
               "`change the color palette to emerald and gold`, `increase the guest count to 180`, "
               "`reduce the budget to $40,000`, `find a different photographer`.")
    for n in plan.notes:
        out.append(f"_Note: {n}_")
    return "\n".join(out)


def combined_budget_text(budget, heading: str = "## Budget breakdown") -> str:
    out = [heading, "| Item | Amount | Basis |\n|---|---|---|"]
    out += [f"| {x.category} | {usd(x.amount)} | {x.basis} |" for x in budget.lines]
    out.append(f"| **Total** | **{usd(budget.total)}** | deterministic sum |")
    if budget.budget is not None:
        out.append(f"Budget {usd(budget.budget)} → remaining **{usd(budget.remaining)}**"
                   + (" (**over budget**)" if budget.over_budget else ""))
    if budget.venue_budget and budget.venue_cost and budget.venue_cost > budget.venue_budget:
        out.append(f"_Venue estimate {usd(budget.venue_cost)} is above your venue budget {usd(budget.venue_budget)}._")
    out += [f"_{n}_" for n in budget.notes]
    return "\n".join(out)


def full_plan_cards(plan) -> list:
    if plan.cached_text:
        return []
    cards = []
    venues = [v for v in plan.core.discovery.result.vendors.get("venue", []) if v.shortlisted][:6]
    if venues:
        cards.append(CarouselCardPayload(title="Venues", subtitle=f"{len(venues)} options", items=[CarouselItem(
            id=v.vendor_id, image=v.image_url, title=v.name,
            subtitle=f"{v.rating}★" if v.rating is not None else "No rating",
            secondary_text=(v.address or "")[:80] or None,
            badges=[CarouselBadge(label="LIVE" if v.source.value == "google_places" else "DEMO",
                                  variant="info" if v.source.value == "google_places" else "warning")],
            primary_cta=CtaAction(label="Select", selection={"action": "select", "vendor_id": v.vendor_id}))
            for v in venues]))
    for cat in ("catering", "photography"):
        vs = [v for v in plan.core.discovery.result.vendors.get(cat, []) if v.shortlisted][:6]
        if vs:
            cards.append(CarouselCardPayload(title=cat.title(), subtitle=f"{len(vs)} options", items=[CarouselItem(
                id=v.vendor_id, image=v.image_url, title=v.name,
                subtitle=f"{v.rating}★" if v.rating is not None else "No rating",
                primary_cta=CtaAction(label="Select", selection={"action": "select", "vendor_id": v.vendor_id}))
                for v in vs]))
    design_cards = [c for c in design_plan_cards(plan.design) if isinstance(c, CarouselCardPayload)]
    cards += design_cards
    if plan.approval:
        cards.append(approval_card(plan.approval))
    return cards


def cheaper_text(category: str, vendors) -> str:
    out = [f"## Lower-cost {category} options"]
    for v in vendors:
        level = (v.price_level or "").replace("PRICE_LEVEL_", "").lower() or None
        price = (f"{usd(v.price_estimate)} ({v.price_basis.value})" if v.price_estimate is not None
                 else (f"Google price level: {level}" if level else "price unavailable"))
        out.append(f"- **{v.name}** · {price} · {v.rating or '-'}★")
    out.append("_Ranked by known price; options without price data are listed last. Say `select <name>` to switch._")
    return "\n".join(out)
