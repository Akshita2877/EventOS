"""EventOS Core: the application-specific orchestrator.

Responsibilities: load shared state by event_id, enforce step dependencies (auto-running
prerequisites), run independent work concurrently, gate every commitment behind an
explicit approval, record each module invocation in ``agent_runs``, and persist results.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from eventos.agents.budget import BudgetAgent, BudgetReport, allocate, fmt_usd
from eventos.agents.compatibility import CompatibilityEngine, overall_status
from eventos.agents.contingency import ContingencyAgent, ReplacementPlan
from eventos.agents.coordination import CoordinationAgent, CoordinationReport
from eventos.agents.design_execution import (
    DESIGN_CATEGORIES,
    collect_evidence,
    dedupe_across_categories,
    estimate_design,
    evaluate_design,
    score_style,
    style_summary,
    style_terms,
    vendor_style_brief,
)
from eventos.agents.event_understanding import (
    EventUnderstandingAgent,
    UnderstandingResult,
)
from eventos.agents.inspiration import (
    InspirationAgent,
    InspirationResult,
    theme_from_styles,
)
from eventos.agents.inspiration_studio import InspirationStudio, StudioResult
from eventos.agents.negotiation import NegotiationAgent, draft_design_inquiry
from eventos.agents.quotation import QuotationAgent, QuoteComparison, normalize
from eventos.agents.vendor_discovery import (
    ALL_CATEGORIES,
    DiscoveryResult,
    VendorDiscoveryAgent,
)
from eventos.config import Settings, get_settings
from eventos.core.event_context import EventContext, load_context
from eventos.core.execution import StepFailed, UserInputError, run_step
from eventos.database.repository import NotFoundError, Repository
from eventos.integrations.email_provider import EmailProvider, SimulatedEmailProvider
from eventos.integrations.image_search import (
    ImageProviderError,
    ImageSearchProvider,
    build_image_provider,
)
from eventos.integrations.llm_provider import LLMProvider, build_llm_provider
from eventos.integrations.places_provider import (
    DemoVendorProvider,
    DiscoveryProvider,
    GooglePlacesProvider,
)
from eventos.integrations.vision_provider import (
    ImageRef,
    VisionProvider,
    build_vision_provider,
)
from eventos.models.approval import Approval, ApprovalAction, ApprovalStatus
from eventos.models.booking import (
    Booking,
    BookingStatus,
    CancellationEvent,
    CancellationStatus,
    CompatibilityResult,
    CompatibilityStatus,
    Negotiation,
    NegotiationStatus,
)
from eventos.models.event import EventBrief, EventStatus, WorkflowStage
from eventos.models.quotation import Quotation, QuoteStatus
from eventos.models.task import EventTask, TaskStatus
from eventos.models.vendor import PriceBasis, Vendor

log = logging.getLogger("eventos.core")

BOOKING_TASK = {"venue": "confirm_venue", "catering": "book_catering",
                "photography": "book_photography", "decor": "book_decor"}


@dataclass
class DiscoveryOutcome:
    result: DiscoveryResult
    selections: dict[str, Vendor]
    skipped: dict[str, str] = field(default_factory=dict)  # vendor_id -> why it wasn't auto-selected


@dataclass
class CompatibilityOutcome:
    results: list[CompatibilityResult]
    overall: CompatibilityStatus
    selections: dict[str, Vendor]
    prerequisites_run: list[str] = field(default_factory=list)
    brief: EventBrief | None = None


@dataclass
class ApprovalRequest:
    approval: Approval
    message: str


@dataclass
class NegotiationOutcome:
    negotiation: Negotiation
    approval: Approval
    rationale: str
    current_total: str


@dataclass
class DecisionOutcome:
    approval: Approval
    applied: bool
    messages: list[str]


@dataclass
class DesignPlan:
    profile: Any
    style_summary: str
    shortlist: dict[str, list[Vendor]]
    picks: dict[str, Vendor]
    compatibility: list[CompatibilityResult]
    estimate: Any
    inquiries: list[Negotiation]
    approval: Approval | None
    notes: list[str]
    sources: dict[str, str]


@dataclass
class PlanOverview:
    discovery: DiscoveryOutcome
    compatibility: CompatibilityOutcome
    budget: BudgetReport
    tasks: CoordinationReport


@dataclass
class EventStatusSummary:
    ctx: EventContext
    budget: dict | None
    runs: int
    failed_runs: int
    open_cancellations: list[CancellationEvent]


class EventOSCore:
    def __init__(
        self,
        repo: Repository,
        llm: LLMProvider,
        vision: VisionProvider,
        demo_provider: DemoVendorProvider,
        places: DiscoveryProvider | None,
        email: EmailProvider,
        settings: Settings,
        today: date | None = None,
        image_provider: ImageSearchProvider | None = None,
        image_provider_error: str | None = None,
    ):
        self.repo = repo
        self.settings = settings
        self.llm = llm
        self._today = today
        self.understanding = EventUnderstandingAgent(llm, today=today)
        self.inspiration = InspirationAgent(llm, vision, settings.agentverse_api_key)
        self.discovery = VendorDiscoveryAgent(demo_provider, places, settings.vendor_source)
        self.compat = CompatibilityEngine()
        self.budget = BudgetAgent()
        self.quotes = QuotationAgent(llm)
        self.negotiation = NegotiationAgent(email)
        self.coordination = CoordinationAgent()
        self.contingency = ContingencyAgent(self.compat, self.budget, self.coordination)
        self.studio = InspirationStudio(repo, image_provider, vision, settings.agentverse_api_key,
                                        image_provider_error, llm=llm)
        from eventos.core.planning_workflow import PlanningWorkflow

        self.workflow = PlanningWorkflow(self)

    @classmethod
    def from_settings(cls, settings: Settings | None = None, **overrides) -> EventOSCore:
        s = settings or get_settings()
        places = GooglePlacesProvider(s.google_maps_api_key) if s.google_maps_api_key else None
        try:
            image_provider, image_error = build_image_provider(s), None
        except ImageProviderError as exc:
            image_provider, image_error = None, str(exc)
        kwargs = dict(
            image_provider=image_provider,
            image_provider_error=image_error,
            repo=Repository(s.database_url),
            llm=build_llm_provider(s),
            vision=build_vision_provider(s),
            demo_provider=DemoVendorProvider(),
            places=places,
            email=SimulatedEmailProvider(),
            settings=s,
        )
        kwargs.update(overrides)
        return cls(**kwargs)

    @property
    def today(self) -> date:
        return self._today or date.today()

    # --------------------------------------------------------------- helpers
    def _ctx(self, event_id: str) -> EventContext:
        try:
            return load_context(self.repo, event_id)
        except NotFoundError as exc:
            raise UserInputError(str(exc)) from exc

    def _require_complete(self, ctx: EventContext) -> None:
        missing = ctx.brief.missing_fields()
        if missing:
            raise UserInputError(
                "I still need: " + ", ".join(m.replace("_", " ") for m in missing) + " before I can do that."
            )

    def _resolve_vendor(self, ctx: EventContext, ref: str, category: str | None = None) -> Vendor:
        ref_l = ref.strip().lower()
        pool = [v for vs in ctx.vendors.values() for v in vs if category is None or v.category.value == category]
        for v in pool:
            if v.vendor_id.lower() == ref_l:
                return v
        matches = [v for v in pool if ref_l and ref_l in v.name.lower()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise UserInputError(f"I couldn't find a vendor matching '{ref}'.")
        raise UserInputError(f"'{ref}' matches several vendors: " + ", ".join(v.name for v in matches[:5]))

    def _new_approval(self, event_id: str, action: ApprovalAction, summary: str, details: list[str],
                      payload: dict, supersede_key: str) -> Approval:
        for old in self.repo.list_approvals(event_id, ApprovalStatus.PENDING):
            if old.action == action and old.payload.get("supersede_key") == supersede_key:
                self.repo.save_approval(old.model_copy(update={
                    "status": ApprovalStatus.SUPERSEDED, "decided_at": datetime.now(timezone.utc)}))
        approval = Approval(approval_id=self.repo.new_approval_id(), event_id=event_id, action=action,
                            summary=summary, details=details,
                            payload={**payload, "supersede_key": supersede_key})
        return self.repo.save_approval(approval)

    def _set_status(self, brief: EventBrief, status: EventStatus) -> None:
        if brief.status != status and brief.is_complete():
            self.repo.save_event(brief.model_copy(update={"status": status}))

    # ------------------------------------------------------- 1. understanding
    async def understand(self, text: str, event_id: str | None = None) -> UnderstandingResult:
        existing = self.repo.get_event(event_id) if event_id and self.repo.event_exists(event_id) else None
        target_id = existing.event_id if existing else EventBrief().event_id
        result: UnderstandingResult = await run_step(
            self.repo, "event_understanding", "understand", target_id,
            lambda: self.understanding.understand(text, existing, new_event_id=target_id), timeout_s=40,
        )
        self.repo.save_event(result.brief)
        return result

    def create_event_from_dict(self, data: dict) -> EventBrief:
        result = self.understanding.merge(None, data)
        if result.missing_fields:
            raise UserInputError("missing fields: " + ", ".join(result.missing_fields))
        return self.repo.save_event(result.brief)

    # --------------------------------------------------------- 2. inspiration
    async def analyze_inspiration(self, event_id: str, text: str | None = None,
                                  images: list[ImageRef] | None = None, sample: bool = False) -> InspirationResult:
        self._ctx(event_id)
        if sample:
            fn = lambda: self.inspiration.sample(event_id)  # noqa: E731
        elif images:
            fn = lambda: self.inspiration.from_images(event_id, images, text or "")  # noqa: E731
        else:
            fn = lambda: self.inspiration.from_text(event_id, text or "")  # noqa: E731
        result: InspirationResult = await run_step(self.repo, "inspiration", "analyze", event_id, fn, timeout_s=90)
        if result.profile:
            self.repo.save_inspiration(result.profile)
            result.brief_updates = self._apply_inspiration_to_brief(event_id, result.profile)
        return result

    def _apply_inspiration_to_brief(self, event_id: str, profile) -> list[str]:
        """Fill the brief's palette / theme from the profile only when the user hasn't set them."""
        brief = self.repo.get_event(event_id)
        updates: dict = {}
        if not brief.color_palette and profile.colors:
            updates["color_palette"] = profile.colors[:4]
        theme = theme_from_styles(profile.style_keywords)
        if not brief.theme and theme:
            updates["theme"] = theme
        if updates:
            self.repo.save_event(brief.model_copy(update=updates))
        return list(updates)

    # --------------------------------------------------- 2b. inspiration studio
    async def studio_action(self, event_id: str, action: str, **kw) -> StudioResult:
        """Run one Inspiration Studio action (search / more / direction / view / add / remove / round / board)."""
        self._ctx(event_id)
        brief = self.repo.get_event(event_id)
        event_word = {"birthday": "birthday party", "corporate": "corporate event", "conference": "conference event",
                      "other": "party"}.get(brief.event_type.value if brief.event_type else "wedding", "wedding")
        fns = {
            "search": lambda: self.studio.search(event_id, kw.get("text", ""), brief),
            "more": lambda: self.studio.more_like_this(event_id, kw["image"], event_word),
            "direction": lambda: self.studio.different_direction(event_id, kw["image"], event_word),
            "view": lambda: self.studio.view(event_id, kw["image"]),
            "add": lambda: self.studio.add(event_id, kw["image"]),
            "remove": lambda: self.studio.remove(event_id, kw["image"]),
            "round": lambda: self.studio.go_to_round(event_id, kw.get("round_no"), kw.get("offset", 0)),
            "board": lambda: self.studio.board(event_id),
            "explore": lambda: self.studio.explore(event_id, brief),
            "continue": lambda: self.studio.continue_browsing(event_id, brief),
            "refine": lambda: self.studio.refine(event_id, kw.get("changes", {})),
            "confirm": lambda: self.studio.confirm(event_id),
        }
        try:
            result = await run_step(self.repo, "inspiration_studio", action, event_id, fns[action], timeout_s=120)
            self.workflow.after_studio_action(event_id, action)
            return result
        except StepFailed as exc:
            if "StudioError" in exc.error:  # user-facing problem; message already explains it
                raise UserInputError(exc.error.split(": ", 1)[-1]) from exc
            raise

    async def finish_mood_board(self, event_id: str) -> StudioResult:
        """Analyze the whole board into a style profile. Vendor work waits for the user's confirmation."""
        try:
            result: StudioResult = await run_step(self.repo, "inspiration_studio", "finish", event_id,
                                                  lambda: self.studio.finish(event_id), timeout_s=150)
        except StepFailed as exc:
            if "StudioError" in exc.error:
                raise UserInputError(exc.error.split(": ", 1)[-1]) from exc
            raise
        self._sync_style_to_event(event_id, result.profile)
        self.workflow.set_stage(event_id, WorkflowStage.STYLE_ANALYSIS)
        return result

    def _sync_style_to_event(self, event_id: str, profile) -> None:
        insp = self.inspiration._finish(InspirationStudio.to_inspiration_profile(event_id, profile))
        self.repo.save_inspiration(insp)
        self._apply_inspiration_to_brief(event_id, insp)

    async def refine_style(self, event_id: str, changes: dict[str, str]) -> StudioResult:
        result = await self.studio_action(event_id, "refine", changes=changes)
        self._sync_style_to_event(event_id, result.profile)
        return result

    async def confirm_style_and_execute(self, event_id: str) -> DesignPlan:
        """User approved the interpretation: run the design-execution workflow directly."""
        await self.studio_action(event_id, "confirm")
        return await self.execute_design(event_id)

    async def confirm_style(self, event_id: str) -> EventBrief:
        """User approved the interpretation: next stage is the event requirements card."""
        await self.studio_action(event_id, "confirm")
        return await self.workflow.start_requirements(event_id)

    async def execute_design(self, event_id: str) -> DesignPlan:
        ctx = self._ctx(event_id)
        brief = ctx.brief
        board = self.repo.get_mood_board(event_id)
        profile = board.style_profile
        if profile is None or not profile.confirmed:
            raise UserInputError("Finish your mood board and confirm the style first.")
        if not brief.location:
            raise UserInputError("Which city is the event in? I need it to find vendors near you.")
        search_brief = brief.model_copy(update={"guest_count": brief.guest_count or 100})
        notes: list[str] = []
        disc: DiscoveryResult = await run_step(
            self.repo, "vendor_discovery", "discover_design", event_id,
            lambda: self.discovery.discover(search_brief, ctx.inspiration, DESIGN_CATEGORIES), timeout_s=90, retries=1)
        notes += disc.notes
        if set(disc.source_used.values()) == {"demo"}:
            notes.append("No live vendor search configured (GOOGLE_MAPS_API_KEY): only DEMO florists are available; "
                         "decorators, planners, lighting and rentals need live search.")
        by_cat = dedupe_across_categories({c: [v for v in vs if not v.excluded_reason] for c, vs in disc.vendors.items()})
        all_vendors = [v for vs in by_cat.values() for v in vs[:6]]
        evidence = await run_step(self.repo, "vendor_discovery", "style_evidence", event_id,
                                  lambda: collect_evidence(all_vendors), timeout_s=60)
        terms = style_terms(profile)
        shortlist: dict[str, list[Vendor]] = {}
        for cat, vs in by_cat.items():
            scored = [score_style(v, evidence.get(v.vendor_id, []), terms) for v in vs[:6]]
            scored.sort(key=lambda v: v.style_score, reverse=True)
            shortlist[cat] = [self.repo.upsert_vendor(v) for v in scored[:3]]
        picks = {c: vs[0] for c, vs in shortlist.items() if vs}
        venue = ctx.selected_vendor("venue")
        compat = evaluate_design(brief, profile, venue, picks)
        if venue is None:
            notes.append("No venue selected yet: venue rules for installations and candles are unverified.")
        allocation = allocate(brief.budget)["decor"] if brief.budget else None
        estimate = estimate_design(profile, brief, allocation)
        style = style_summary(profile, brief.event_type.value if brief.event_type else "event")
        details = [x for x in (
            f"Colors: {', '.join(profile.color_palette[:4])}" if profile.color_palette else None,
            f"Flowers: {', '.join(profile.flowers[:3])}" if profile.flowers else None,
            f"Decor: {', '.join(profile.decor_elements[:4])}" if profile.decor_elements else None,
            f"Lighting: {profile.lighting}" if profile.lighting else None,
            f"Guests: {brief.guest_count}" if brief.guest_count else None) if x]
        vendor_style = vendor_style_brief(profile)
        inquiries = [self.repo.save_negotiation(draft_design_inquiry(brief, v, vendor_style, details))
                     for v in picks.values()]
        approval = None
        if inquiries:
            approval = self._new_approval(
                event_id, ApprovalAction.SEND_INQUIRIES, f"Send {len(inquiries)} design inquiries",
                [f"To: {n.vendor_name}" for n in inquiries]
                + ["Email delivery is not configured: approving marks them ready; nothing is sent automatically."],
                {"negotiation_ids": [n.negotiation_id for n in inquiries]}, supersede_key="design_inquiries")
        board.execution = {
            "shortlist": {c: [v.vendor_id for v in vs] for c, vs in shortlist.items()},
            "estimate_total": str(estimate.total), "tier": estimate.tier,
            "inquiries": [n.negotiation_id for n in inquiries],
            "approval_id": approval.approval_id if approval else None,
        }
        self.repo.save_mood_board(board)
        return DesignPlan(profile, style, shortlist, picks, compat, estimate, inquiries, approval, notes,
                          dict(disc.source_used))

    # ----------------------------------------------------------- 3. discovery
    async def discover_vendors(self, event_id: str, source: str | None = None,
                               categories: tuple[str, ...] = ALL_CATEGORIES,
                               keywords: list[str] | None = None) -> DiscoveryOutcome:
        ctx = self._ctx(event_id)
        self._require_complete(ctx)
        search_brief = ctx.brief
        if keywords or ctx.brief.venue_type or ctx.brief.indoor_outdoor:
            prefs = list(keywords or []) + [p for p in (ctx.brief.venue_type, ctx.brief.indoor_outdoor)
                                            if p and p != "either"]
            search_brief = ctx.brief.model_copy(update={"venue_preferences": prefs + ctx.brief.venue_preferences})
        if ctx.brief.zip_code and ctx.brief.zip_code not in (ctx.brief.location or ""):
            search_brief = search_brief.model_copy(update={"location": f"{ctx.brief.location} {ctx.brief.zip_code}"})
        result: DiscoveryResult = await run_step(
            self.repo, "vendor_discovery", "discover", event_id,
            lambda: self.discovery.discover(search_brief, ctx.inspiration, categories, source),
            timeout_s=60, retries=1,
        )
        stored: dict[str, list[Vendor]] = {}
        for cat, vendors in result.vendors.items():
            stored[cat] = [self.repo.upsert_vendor(v) for v in vendors]
            # Vendors from an earlier search that weren't returned this time leave the shortlist.
            fresh = {v.vendor_id for v in stored[cat]}
            for old in ctx.vendors.get(cat, []):
                if old.vendor_id not in fresh and old.shortlisted:
                    self.repo.upsert_vendor(old.model_copy(update={"shortlisted": False}))
        result.vendors = stored
        skipped: dict[str, str] = {}
        selections = self._auto_select(event_id, skipped)
        self._set_status(self.repo.get_event(event_id), EventStatus.VENDORS_SHORTLISTED)
        return DiscoveryOutcome(result, selections, skipped)

    def _auto_select(self, event_id: str, skipped: dict[str, str] | None = None) -> dict[str, Vendor]:
        """Keep valid user selections and bookings; otherwise propose the best-ranked vendor
        that is compatible with the vendors chosen so far (venue first)."""
        ctx = self._ctx(event_id)
        out: dict[str, Vendor] = {}
        for cat in ("venue", "catering", "decor", "photography"):
            booking = ctx.active_booking(cat)
            current = ctx.selected_vendor(cat)
            shortlist = ctx.shortlist(cat)
            if booking:
                chosen = ctx.vendor_by_id(booking.vendor_id)
            elif current and current.shortlisted and not current.excluded_reason:
                chosen = current
            else:
                # Best-ranked vendor that doesn't CONFLICT with vendors already chosen.
                chosen = None
                for v in shortlist:
                    conflicts = [r for r in self.compat.evaluate(ctx.brief, {**out, cat: v})
                                 if r.status == CompatibilityStatus.CONFLICT and v.vendor_id in r.vendor_ids]
                    if not conflicts:
                        chosen = v
                        break
                    if skipped is not None:
                        skipped[v.vendor_id] = "; ".join(r.explanation for r in conflicts)
                chosen = chosen or (shortlist[0] if shortlist else None)
            self.repo.set_selection(event_id, cat, chosen.vendor_id if chosen else None)
            if chosen:
                out[cat] = chosen
        return out

    async def select_vendor(self, event_id: str, vendor_ref: str) -> Vendor:
        ctx = self._ctx(event_id)
        vendor = self._resolve_vendor(ctx, vendor_ref)
        if vendor.excluded_reason:
            raise UserInputError(f"{vendor.name} was excluded: {vendor.excluded_reason}.")
        self.repo.set_selection(event_id, vendor.category.value, vendor.vendor_id)
        return vendor

    async def _ensure_vendors(self, event_id: str, ran: list[str]) -> None:
        ctx = self._ctx(event_id)
        if not any(ctx.vendors.values()):
            await self.discover_vendors(event_id)
            ran.append("vendor discovery")

    # ------------------------------------------------------- 4. compatibility
    async def evaluate_compatibility(self, event_id: str) -> CompatibilityOutcome:
        ran: list[str] = []
        await self._ensure_vendors(event_id, ran)
        ctx = self._ctx(event_id)
        selected = ctx.selected_vendors()
        results = await run_step(self.repo, "compatibility", "evaluate", event_id,
                                 lambda: self.compat.evaluate(ctx.brief, selected))
        self.repo.save_compatibility(results)
        return CompatibilityOutcome(results, overall_status(results), selected, ran, ctx.brief)

    def _feasible(self, brief: EventBrief):
        def check(selection: dict[str, Vendor]) -> tuple[bool, list[CompatibilityResult]]:
            results = self.compat.evaluate(brief, selection)
            return overall_status(results) != CompatibilityStatus.CONFLICT and not any(
                v.excluded_reason for v in selection.values()), results
        return check

    # -------------------------------------------------------------- 5. budget
    async def budget_report(self, event_id: str, with_alternatives: bool = True) -> BudgetReport:
        compat = await self.evaluate_compatibility(event_id)
        ctx = self._ctx(event_id)

        def run() -> BudgetReport:
            report = self.budget.build_report(ctx.brief, compat.selections, ctx.active_quote, compat.results)
            if with_alternatives and (report.over_budget or report.reserves_at_risk):
                shortlists = {c: ctx.shortlist(c) for c in ALL_CATEGORIES}
                report.alternatives = self.budget.find_alternatives(
                    ctx.brief, report, shortlists, ctx.active_quote, self._feasible(ctx.brief))
            return report

        report = await run_step(self.repo, "budget", "build_report", event_id, run)
        self.repo.save_budget_snapshot(event_id, report.to_dict())
        return report

    # ---------------------------------------------------------- 6. quotations
    async def load_sample_quotes(self, event_id: str) -> list[Quotation]:
        ran: list[str] = []
        await self._ensure_vendors(event_id, ran)
        ctx = self._ctx(event_id)
        all_vendors = [v for vs in ctx.vendors.values() for v in vs]
        new = await run_step(self.repo, "quotation", "load_sample_quotes", event_id,
                             lambda: self.quotes.build_sample_quotes(event_id, all_vendors, ctx.quotes))
        for q in new:
            self.repo.save_quote(q)
        return new

    async def add_quote_text(self, event_id: str, vendor_ref: str, text: str) -> Quotation:
        ctx = self._ctx(event_id)
        vendor = self._resolve_vendor(ctx, vendor_ref)
        raw, mode = await run_step(self.repo, "quotation", "parse_text", event_id,
                                   lambda: self.quotes.parse_text(text), timeout_s=40)
        if not raw.get("base_price") and not raw.get("per_guest_price"):
            raise UserInputError("I couldn't find a price in that quote. Include e.g. 'total $4,000' or '$70 per guest'.")
        q = normalize(raw, event_id=event_id, vendor=vendor, status=QuoteStatus.RECEIVED,
                      price_basis=PriceBasis.VENDOR_QUOTED, source=f"user_text ({mode} extraction)")
        for old in ctx.quotes:
            if old.vendor_id == vendor.vendor_id and old.status not in (QuoteStatus.VOID, QuoteStatus.SUPERSEDED):
                self.repo.save_quote(old.model_copy(update={"status": QuoteStatus.SUPERSEDED}))
        return self.repo.save_quote(q)

    async def compare_quotes(self, event_id: str, category: str) -> QuoteComparison:
        ctx = self._ctx(event_id)
        active = {}
        for q in ctx.quotes:
            if q.category.value == category and q.status not in (QuoteStatus.VOID, QuoteStatus.SUPERSEDED):
                active[q.vendor_id] = q
        if not active:
            raise UserInputError(f"No active {category} quotes on file. Say 'load sample quotes' (demo) "
                                 f"or paste a quote: 'quote from <vendor>: ...'.")
        compat_by_vendor = {}
        selected = ctx.selected_vendors()
        for vid in active:
            v = ctx.vendor_by_id(vid)
            if v is None:
                continue
            trial = dict(selected)
            trial[category] = v
            relevant = [r for r in self.compat.evaluate(ctx.brief, trial) if vid in r.vendor_ids]
            compat_by_vendor[vid] = overall_status(relevant) if relevant else CompatibilityStatus.NEEDS_VERIFICATION
        return await run_step(self.repo, "quotation", "compare", event_id,
                              lambda: self.quotes.compare(ctx.brief, list(active.values()), compat_by_vendor))

    # --------------------------------------------------------- 7. negotiation
    async def negotiate(self, event_id: str, category: str) -> NegotiationOutcome:
        ctx = self._ctx(event_id)
        self._require_complete(ctx)
        vendor = ctx.selected_vendor(category)
        if vendor is None:
            raise UserInputError(f"No {category} vendor is selected yet. Run vendor discovery first.")
        quote = ctx.active_quote(vendor.vendor_id)
        allocation = allocate(ctx.brief.budget)[category]
        if quote is None:
            neg = self.negotiation.draft_inquiry(ctx.brief, vendor)
            rationale, total = "No quote on file, so this is an availability/pricing inquiry.", "n/a"
        else:
            neg, bd, rationale = await run_step(
                self.repo, "negotiation", "draft_proposal", event_id,
                lambda: self.negotiation.draft_proposal(ctx.brief, vendor, quote, allocation))
            total = f"{bd.total:,.2f}"
        self.repo.save_negotiation(neg)
        approval = self._new_approval(
            event_id, ApprovalAction.SEND_NEGOTIATION,
            f"Send {neg.kind} to {vendor.name}",
            [f"Target price: ${neg.target_price:,.2f}" if neg.target_price else "Inquiry (no price target)",
             "Email delivery is SIMULATED (no email provider configured)."],
            {"negotiation_id": neg.negotiation_id, "vendor_id": vendor.vendor_id, "category": category},
            supersede_key=f"neg:{category}",
        )
        return NegotiationOutcome(neg, approval, rationale, total)

    # ------------------------------------------------------------ 8. booking
    async def request_booking(self, event_id: str, category: str, vendor_ref: str | None = None) -> ApprovalRequest:
        ctx = self._ctx(event_id)
        self._require_complete(ctx)
        vendor = self._resolve_vendor(ctx, vendor_ref, category) if vendor_ref else ctx.selected_vendor(category)
        if vendor is None:
            raise UserInputError(f"No {category} vendor selected.")
        trial = dict(ctx.selected_vendors())
        trial[category] = vendor
        relevant = [r for r in self.compat.evaluate(ctx.brief, trial) if vendor.vendor_id in r.vendor_ids]
        conflicts = [r for r in relevant if r.status == CompatibilityStatus.CONFLICT]
        if conflicts:
            raise UserInputError(f"I won't request a booking with {vendor.name}: "
                                 + "; ".join(r.explanation for r in conflicts))
        quote = ctx.active_quote(vendor.vendor_id)
        details = [f"Vendor data: {vendor.provenance_label()}"]
        if quote:
            bd = self.budget.vendor_cost(vendor, ctx.brief, quote)
            details.append(f"Price basis: {bd[1]} - ${bd[0]:,.2f}")
        else:
            details.append("No quote on file - price unconfirmed.")
        nv = [r for r in relevant if r.status == CompatibilityStatus.NEEDS_VERIFICATION]
        if nv:
            details.append("Still to verify: " + "; ".join(r.follow_up or r.explanation for r in nv))
        details.append("Approving records a booking REQUEST (pending vendor confirmation). No payment is made.")
        approval = self._new_approval(
            event_id, ApprovalAction.BOOK_VENDOR, f"Request booking with {vendor.name} ({category})", details,
            {"vendor_id": vendor.vendor_id, "category": category, "quote_id": quote.quote_id if quote else None},
            supersede_key=f"book:{category}",
        )
        return ApprovalRequest(approval, approval.summary)

    async def decide(self, event_id: str, approval_id: str, approve: bool, note: str | None = None) -> DecisionOutcome:
        try:
            approval = self.repo.get_approval(approval_id)
        except NotFoundError as exc:
            raise UserInputError(f"No approval with id {approval_id}.") from exc
        if approval.event_id != event_id:
            raise UserInputError(f"Approval {approval_id} belongs to a different event.")
        if approval.status != ApprovalStatus.PENDING:
            raise UserInputError(f"Approval {approval_id} is already {approval.status.value}; nothing to do.")
        now = datetime.now(timezone.utc)
        if not approve:
            approval = self.repo.save_approval(approval.model_copy(update={
                "status": ApprovalStatus.REJECTED, "decided_at": now, "decision_note": note}))
            return DecisionOutcome(approval, False, [f"Rejected: {approval.summary}. Nothing was changed."])
        handler = {
            ApprovalAction.BOOK_VENDOR: self._apply_booking,
            ApprovalAction.SEND_NEGOTIATION: self._apply_negotiation,
            ApprovalAction.APPLY_REPLACEMENT: self._apply_replacement,
            ApprovalAction.SEND_INQUIRIES: self._apply_inquiries,
        }[approval.action]
        messages = await run_step(self.repo, "approvals", f"apply_{approval.action.value}", event_id,
                                  lambda: handler(approval))
        approval = self.repo.save_approval(approval.model_copy(update={
            "status": ApprovalStatus.APPLIED, "decided_at": now, "decision_note": note}))
        return DecisionOutcome(approval, True, messages)

    def _create_booking(self, event_id: str, vendor: Vendor, category: str, quote_id: str | None,
                        approval_id: str) -> Booking:
        booking = self.repo.save_booking(Booking(
            event_id=event_id, vendor_id=vendor.vendor_id, vendor_name=vendor.name, category=category,
            quote_id=quote_id, approved_via=approval_id,
            notes=["Booking request recorded. Awaiting vendor confirmation; not confirmed."]))
        if quote_id:
            q = self.repo.get_quote(quote_id)
            self.repo.save_quote(q.model_copy(update={"status": QuoteStatus.ACCEPTED_PENDING_CONFIRMATION}))
        task = self.repo.get_task_by_key(event_id, BOOKING_TASK[category])
        if task:
            self.repo.upsert_task(task.model_copy(update={
                "status": TaskStatus.IN_PROGRESS, "vendor_id": vendor.vendor_id,
                "notes": task.notes + [f"Booking requested with {vendor.name}; awaiting confirmation."]}))
        self.repo.set_selection(event_id, category, vendor.vendor_id)
        return booking

    def _apply_booking(self, approval: Approval) -> list[str]:
        p = approval.payload
        vendor = self.repo.get_vendor(p["vendor_id"])
        ctx = self._ctx(approval.event_id)
        existing = ctx.active_booking(p["category"])
        if existing and existing.vendor_id == vendor.vendor_id:
            return [f"A booking request with {vendor.name} already exists ({existing.status.value})."]
        booking = self._create_booking(approval.event_id, vendor, p["category"], p.get("quote_id"), approval.approval_id)
        self._set_status(ctx.brief, EventStatus.BOOKING_IN_PROGRESS)
        return [f"Booking request recorded for {vendor.name}: status **{booking.status.value}**.",
                "It is NOT confirmed until the vendor confirms. No payment was made and no email was sent."]

    def _apply_negotiation(self, approval: Approval) -> list[str]:
        neg = self.repo.get_negotiation(approval.payload["negotiation_id"])
        vendor = self.repo.get_vendor(neg.vendor_id)
        neg, result = self.negotiation.send(neg, vendor)
        msgs = [("Email sent (provider confirmed)." if result.delivered else
                 f"Message prepared but NOT sent: {result.detail}")]
        if neg.kind == "proposal" and neg.original_quote_id:
            original = self.repo.get_quote(neg.original_quote_id)
            brief = self.repo.get_event(approval.event_id)
            counter, reply = self.negotiation.simulate_counter_offer(neg, original, brief.guest_count)
            self.repo.save_quote(counter)
            self.repo.save_quote(original.model_copy(update={"status": QuoteStatus.SUPERSEDED}))
            neg = neg.model_copy(update={"status": NegotiationStatus.COUNTER_RECEIVED,
                                         "counter_quote_id": counter.quote_id, "simulated_reply": reply})
            from eventos.agents.budget import quote_breakdown
            before = quote_breakdown(original, brief.guest_count).total
            after = quote_breakdown(counter, brief.guest_count).total
            msgs += [reply, f"Counter-offer comparison: ${before:,.2f} -> ${after:,.2f} "
                     f"(saves ${before - after:,.2f}). Target was ${neg.target_price:,.2f}.",
                     "The counter-offer is now the active (simulated) quote. Nothing has been booked."]
        self.repo.save_negotiation(neg)
        return msgs

    def _apply_inquiries(self, approval: Approval) -> list[str]:
        sent, not_sent = [], []
        for nid in approval.payload.get("negotiation_ids", []):
            neg = self.repo.get_negotiation(nid)
            vendor = self.repo.get_vendor(neg.vendor_id)
            contact = neg.delivery_note
            neg, result = self.negotiation.send(neg, vendor)
            self.repo.save_negotiation(neg.model_copy(update={"delivery_note": f"{result.detail} {contact or ''}".strip()}))
            (sent if result.delivered else not_sent).append(f"{vendor.name} ({contact or 'no contact'})")
        msgs = []
        if sent:
            msgs.append("Sent (provider confirmed): " + "; ".join(sent))
        if not_sent:
            msgs.append("Approved but NOT sent, because no email provider is configured. Contact them directly: "
                        + "; ".join(not_sent))
        msgs.append("No vendor replies exist yet. EventOS will not invent any; paste a reply with "
                    "`quote from <vendor>: <text>` when you receive one.")
        return msgs

    def _apply_replacement(self, approval: Approval) -> list[str]:
        p = approval.payload
        event_id = approval.event_id
        vendor = self.repo.get_vendor(p["vendor_id"])
        cancellation = self.repo.get_cancellation(p["cancellation_id"])
        cat = cancellation.category
        quote = None
        ctx = self._ctx(event_id)
        quote = ctx.active_quote(vendor.vendor_id)
        booking = self._create_booking(event_id, vendor, cat, quote.quote_id if quote else None, approval.approval_id)
        self.repo.save_cancellation(cancellation.model_copy(update={
            "status": CancellationStatus.RESOLVED, "replacement_vendor_id": vendor.vendor_id}))
        reset = []
        for t in self.coordination.affected_by_category(ctx.tasks, cat):
            if t.key == BOOKING_TASK.get(cat):
                continue
            if t.status != TaskStatus.PENDING:
                self.repo.upsert_task(t.model_copy(update={
                    "status": TaskStatus.PENDING, "notes": t.notes + [f"Reopened after {cancellation.vendor_name} cancelled."]}))
                reset.append(t.key)
        brief = self.repo.get_event(event_id)
        self._set_status(brief, EventStatus.BOOKING_IN_PROGRESS)
        return [f"Replacement applied: {cat} is now **{vendor.name}** (booking {booking.status.value}).",
                f"Cancellation {cancellation.cancellation_id} marked resolved.",
                f"Reopened tasks: {', '.join(reset) if reset else 'none needed'}.",
                "The new vendor must still confirm; availability was not verified with the real vendor."]

    # -------------------------------------------------------- 9. coordination
    async def tasks(self, event_id: str) -> CoordinationReport:
        ctx = self._ctx(event_id)
        self._require_complete(ctx)

        def run() -> CoordinationReport:
            for t in self.coordination.generate(ctx.brief, ctx.tasks):
                self.repo.upsert_task(t)
            return self.coordination.report(self.repo.list_tasks(event_id), self.today)

        return await run_step(self.repo, "coordination", "generate_and_report", event_id, run)

    async def complete_task(self, event_id: str, key: str) -> EventTask:
        task = self.repo.get_task_by_key(event_id, key.strip().lower())
        if task is None:
            raise UserInputError(f"No task with key '{key}'. Say 'show tasks' to list them.")
        return self.repo.upsert_task(task.model_copy(update={"status": TaskStatus.DONE}))

    # ----------------------------------------------------- full planning pass
    async def plan(self, event_id: str, source: str | None = None) -> PlanOverview:
        discovery = await self.discover_vendors(event_id, source)
        compat = await self.evaluate_compatibility(event_id)
        # Budget and task generation are independent once compatibility is known.
        budget, tasks = await asyncio.gather(self.budget_report(event_id), self.tasks(event_id))
        return PlanOverview(discovery, compat, budget, tasks)

    # ------------------------------------------------- 10-12. contingency
    async def simulate_cancellation(self, event_id: str, category: str = "catering") -> tuple[ReplacementPlan, Approval | None]:
        ctx = self._ctx(event_id)
        self._require_complete(ctx)
        steps: list[str] = []
        booking = ctx.active_booking(category)
        vendor = ctx.vendor_by_id(booking.vendor_id) if booking else ctx.selected_vendor(category)
        if vendor is None:
            raise UserInputError(f"There is no selected or booked {category} vendor to cancel.")
        days_before = (ctx.brief.date - self.today).days if ctx.brief.date else None
        # Capture the pre-cancellation cost and budget BEFORE voiding the vendor's quote.
        prior_quote = ctx.active_quote(vendor.vendor_id)
        old_cost = self.budget.vendor_cost(vendor, ctx.brief, prior_quote)[0]
        old_cost += sum(self.budget._extras_for(vendor, prior_quote, ctx.compatibility).values(), Decimal("0"))
        budget_before = None
        if ctx.brief.budget:
            budget_before = self.budget.build_report(ctx.brief, {**ctx.selected_vendors(), category: vendor},
                                                     ctx.active_quote, ctx.compatibility)
        cancellation = CancellationEvent(
            event_id=event_id, vendor_id=vendor.vendor_id, vendor_name=vendor.name, category=category,
            booking_id=booking.booking_id if booking else None, simulated=True,
            reason="SIMULATED cancellation for demonstration: vendor reports a staffing shortage.",
            days_before_event=days_before)
        self.repo.save_cancellation(cancellation)
        if booking:
            self.repo.save_booking(booking.model_copy(update={"status": BookingStatus.CANCELLED_BY_VENDOR}))
        q = ctx.active_quote(vendor.vendor_id)
        if q:
            self.repo.save_quote(q.model_copy(update={"status": QuoteStatus.VOID}))
        self.repo.upsert_vendor(vendor.model_copy(update={"shortlisted": False,
                                                          "excluded_reason": "cancelled (simulated)"}))
        self.repo.set_selection(event_id, category, None)
        steps.append(f"1. Received SIMULATED cancellation from {vendor.name} ({category})"
                     + (f", {days_before} days before the event." if days_before is not None else "."))

        ctx = self._ctx(event_id)
        shortlist = [v for v in ctx.vendors.get(category, []) if v.vendor_id != vendor.vendor_id]
        steps.append(f"3. Retrieved existing {category} shortlist: {len(ctx.shortlist(category))} viable vendors on file.")
        feasible = [v for v in ctx.shortlist(category)
                    if overall_status([r for r in self.compat.evaluate(ctx.brief, {**ctx.selected_vendors(), category: v})
                                       if v.vendor_id in r.vendor_ids]) != CompatibilityStatus.CONFLICT]
        if len(feasible) < 2:
            await self.discover_vendors(event_id, categories=(category,))
            ctx = self._ctx(event_id)
            shortlist = [v for v in ctx.vendors.get(category, []) if v.vendor_id != vendor.vendor_id]
            steps.append(f"4. Only {len(feasible)} feasible alternatives on file; ran a new {category} search.")
        else:
            steps.append(f"4. {len(feasible)} feasible alternatives already on file; no new search needed.")

        # Make sure the latest compatibility snapshot reflects current selections for the budget.
        self.repo.save_compatibility(self.compat.evaluate(ctx.brief, ctx.selected_vendors()))
        ctx = self._ctx(event_id)
        plan: ReplacementPlan = await run_step(
            self.repo, "contingency", "build_plan", event_id,
            lambda: self.contingency.build_plan(ctx, cancellation, shortlist, steps, old_cost, budget_before))
        approval = None
        if plan.chosen:
            c = plan.chosen
            details = [f"Compatibility: {c.status.value}", f"Cost: ${c.cost:,.2f} ({c.cost_basis}); "
                       f"change vs cancelled vendor: {'+' if c.cost_delta >= 0 else '-'}${abs(c.cost_delta):,.2f}",
                       f"Availability: {c.availability}"]
            if plan.budget_after:
                details.append(f"Budget after: {fmt_usd(plan.budget_after.planned_vendor_total)} planned, "
                               f"{fmt_usd(plan.budget_after.remaining)} remaining")
            approval = self._new_approval(
                event_id, ApprovalAction.APPLY_REPLACEMENT,
                f"Replace {vendor.name} with {c.vendor.name} ({category})", details,
                {"vendor_id": c.vendor.vendor_id, "cancellation_id": cancellation.cancellation_id, "category": category},
                supersede_key=f"replace:{category}")
            self.repo.save_cancellation(cancellation.model_copy(update={"status": CancellationStatus.PLAN_PROPOSED}))
            plan.cancellation = self.repo.get_cancellation(cancellation.cancellation_id)
        brief = self.repo.get_event(event_id)
        self._set_status(brief, EventStatus.CONTINGENCY)
        return plan, approval

    # -------------------------------------------------------------- status
    async def status(self, event_id: str) -> EventStatusSummary:
        ctx = self._ctx(event_id)
        runs = self.repo.list_runs(event_id)
        return EventStatusSummary(
            ctx=ctx, budget=self.repo.latest_budget_snapshot(event_id), runs=len(runs),
            failed_runs=sum(1 for r in runs if r.status.value == "failed"),
            open_cancellations=[c for c in self.repo.list_cancellations(event_id)
                                if c.status != CancellationStatus.RESOLVED])

    def history(self, event_id: str):
        return self.repo.list_runs(event_id)


__all__ = ["EventOSCore", "UserInputError"]
