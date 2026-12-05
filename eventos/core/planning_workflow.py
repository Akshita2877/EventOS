"""Inspiration-first planning workflow (stages, requirements, brief confirmation, full execution).

Order of operations (enforced here, persisted on the event as ``workflow_stage``):

  discovery -> mood board -> FINISH -> style analysis -> CONFIRM STYLE -> event requirements
  -> brief confirmation -> CONFIRM BRIEF -> multi-agent execution -> final plan -> modifications

Execution reuses the existing agents: EventOS Core ``plan`` (venue/catering/photography/decor discovery,
compatibility, budget, tasks), ``execute_design`` (decorators, florists, planners, lighting, rentals with
style evidence), videography discovery, and the negotiation drafts. Totals are deterministic.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from eventos.agents.budget import RESERVE_CATEGORIES, allocate, money
from eventos.agents.design_execution import vendor_style_brief
from eventos.agents.negotiation import draft_design_inquiry
from eventos.core.execution import UserInputError
from eventos.models.approval import Approval, ApprovalAction
from eventos.models.booking import CompatibilityResult, CompatibilityStatus
from eventos.models.event import EventBrief, EventType, WorkflowStage
from eventos.models.vendor import Vendor

if TYPE_CHECKING:
    from eventos.core.orchestrator import DesignPlan, EventOSCore, PlanOverview

log = logging.getLogger("eventos.workflow")

DISCOVERY_STAGES = {None, WorkflowStage.INSPIRATION_DISCOVERY, WorkflowStage.MOOD_BOARD_BUILDING,
                    WorkflowStage.MOOD_BOARD_REVIEW}
POST_PLAN_STAGES = {WorkflowStage.FINAL_PLAN, WorkflowStage.PLAN_MODIFICATION}
VIDEO_BENCHMARK = Decimal("2800")  # EventOS planning benchmark, used only when no videographer quote exists
CATEGORY_WORDS = {
    "venue": ("venue", "venues", "hall", "location"), "catering": ("caterer", "caterers", "catering", "food"),
    "photography": ("photographer", "photographers", "photography"),
    "videography": ("videographer", "videographers", "videography", "video"),
    "decorator": ("decorator", "decorators", "designer", "designers", "decor company"),
    "decor": ("florist", "florists", "flowers", "floral"), "planner": ("planner", "planners", "coordinator"),
    "lighting": ("lighting", "lights"), "rentals": ("rental", "rentals", "furniture"),
}
VENUE_ALTERNATIVES = ["banquet hall", "garden estate", "hotel ballroom", "winery", "historic mansion", "barn"]


def category_from_text(text: str) -> str | None:
    low = text.lower()
    for cat, words in CATEGORY_WORDS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", low) for w in words):
            return cat
    return None


def _dec(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        d = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        return None
    return d if d > 0 else None


def _date(value) -> date | None:
    if not value:
        return None
    v = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    from eventos.agents.event_understanding import parse_date
    return parse_date(v)


@dataclass
class BudgetLine:
    category: str
    amount: Decimal
    basis: str


@dataclass
class CombinedBudget:
    lines: list[BudgetLine]
    total: Decimal
    budget: Decimal | None
    reserves: Decimal
    venue_budget: Decimal | None = None
    venue_cost: Decimal | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal | None:
        return money(self.budget - self.total) if self.budget is not None else None

    @property
    def over_budget(self) -> bool:
        return self.budget is not None and self.total > self.budget


@dataclass
class FullPlan:
    brief: EventBrief
    board_size: int
    core: PlanOverview
    design: DesignPlan
    videographers: list[Vendor]
    budget: CombinedBudget
    compatibility: list[CompatibilityResult]
    inquiries: list
    approval: Approval | None
    notes: list[str] = field(default_factory=list)
    cached_text: str | None = None  # same brief re-confirmed: previously rendered plan


def combined_budget(core_budget, estimate, brief: EventBrief, want_video: bool,
                    video: list[Vendor]) -> CombinedBudget:
    """Deterministic total across all services; each line keeps its basis (quote / estimate)."""
    lines: list[BudgetLine] = []
    venue_cost = None
    for line in core_budget.lines:
        if line.category == "decor":
            continue  # replaced by the design breakdown below
        if line.vendor_name:
            lines.append(BudgetLine(line.category.title(), line.total, f"{line.vendor_name}: {line.basis}"))
            if line.category == "venue":
                venue_cost = line.total
        else:
            lines.append(BudgetLine(line.category.title(), line.allocated, "allocation (no vendor yet)"))
    for d in estimate.lines:
        lines.append(BudgetLine(f"Design: {d.item}", d.amount, f"EventOS benchmark ({estimate.tier})"))
    if want_video:
        basis = f"EventOS benchmark (no quote yet{'; top pick ' + video[0].name if video else ''})"
        lines.append(BudgetLine("Videography", money(VIDEO_BENCHMARK), basis))
    total = money(sum((x.amount for x in lines), Decimal("0")))
    reserves = Decimal("0")
    notes: list[str] = []
    if brief.budget:
        alloc = allocate(brief.budget)
        reserves = money(sum((alloc[c] for c in RESERVE_CATEGORIES), Decimal("0")))
        notes.append(f"Contingency + other reserves ({money(reserves)}) are kept aside for attire, music and surprises.")
    if brief.budget_covers and "venue" in brief.budget_covers.lower() and "except" in brief.budget_covers.lower():
        lines = [x for x in lines if x.category != "Venue"]
        total = money(sum((x.amount for x in lines), Decimal("0")))
        notes.append("Venue excluded from the total (your budget does not cover it).")
    return CombinedBudget(lines, total, money(brief.budget) if brief.budget else None, reserves,
                          money(brief.venue_budget) if brief.venue_budget else None, venue_cost, notes)


class PlanningWorkflow:
    def __init__(self, core: EventOSCore):
        self.core = core

    # ------------------------------------------------------------ stages
    def stage(self, event_id: str) -> WorkflowStage | None:
        return self.core.repo.get_event(event_id).workflow_stage

    def set_stage(self, event_id: str, stage: WorkflowStage, only_from: set | None = None) -> None:
        brief = self.core.repo.get_event(event_id)
        if only_from is not None and brief.workflow_stage not in only_from:
            return
        if brief.workflow_stage != stage:
            self.core.repo.save_event(brief.model_copy(update={"workflow_stage": stage}))

    def after_studio_action(self, event_id: str, action: str) -> None:
        """Discovery actions move the journey forward but never past the mood-board stages."""
        target = {"search": WorkflowStage.INSPIRATION_DISCOVERY, "explore": WorkflowStage.INSPIRATION_DISCOVERY,
                  "more": WorkflowStage.INSPIRATION_DISCOVERY, "direction": WorkflowStage.INSPIRATION_DISCOVERY,
                  "continue": WorkflowStage.INSPIRATION_DISCOVERY, "add": WorkflowStage.MOOD_BOARD_BUILDING,
                  "board": WorkflowStage.MOOD_BOARD_REVIEW}.get(action)
        if target is None:
            return
        order = [WorkflowStage.INSPIRATION_DISCOVERY, WorkflowStage.MOOD_BOARD_BUILDING, WorkflowStage.MOOD_BOARD_REVIEW]
        current = self.stage(event_id)
        if current in POST_PLAN_STAGES:
            return  # browsing after the plan does not reset the journey
        if current is None or (current in order and order.index(target) >= order.index(current)):
            self.set_stage(event_id, target)
        elif current in order and target == WorkflowStage.MOOD_BOARD_BUILDING:
            self.set_stage(event_id, target)

    # ----------------------------------------------------- requirements
    @staticmethod
    def missing_requirements(brief: EventBrief) -> list[str]:
        missing = []
        if brief.event_type is None:
            missing.append("event_type")
        if brief.date is None:
            missing.append("date")
        if not brief.location and not brief.zip_code:
            missing.append("location")
        if brief.guest_count is None:
            missing.append("guest_count")
        if brief.budget is None:
            missing.append("budget")
        return missing

    async def start_requirements(self, event_id: str) -> EventBrief:
        self.set_stage(event_id, WorkflowStage.EVENT_REQUIREMENTS)
        return self.core.repo.get_event(event_id)

    async def submit_requirements(self, event_id: str, values: dict[str, Any]) -> tuple[EventBrief, list[str]]:
        """Merge the requirements card (or typed details) into the brief. Returns (brief, problems)."""
        brief = self.core.repo.get_event(event_id)
        extracted: dict[str, Any] = {}
        if values.get("event_type"):
            try:
                extracted["event_type"] = EventType(str(values["event_type"]).lower())
            except ValueError:
                extracted["event_type"] = EventType.OTHER
        if values.get("date"):
            extracted["date"] = _date(values["date"])
        city = str(values.get("location") or "").strip()
        zip_code = str(values.get("zip_code") or "").strip()
        if city:
            from eventos.agents.event_understanding import parse_location
            extracted["location"] = parse_location(city) or city.title()
        elif zip_code and not brief.location:
            extracted["location"] = zip_code
        if values.get("guests") not in (None, ""):
            try:
                extracted["guest_count"] = int(float(values["guests"]))
            except (TypeError, ValueError):
                pass
        if values.get("budget") not in (None, ""):
            extracted["budget"] = _dec(values["budget"])
        if values.get("currency"):
            extracted["currency"] = str(values["currency"])
        lists = {}
        for key, target in (("dietary", "dietary_requirements"), ("accessibility", "accessibility_requirements")):
            if values.get(key):
                lists[target] = [x.strip() for x in re.split(r",|\band\b", str(values[key])) if x.strip()]
        extracted.update(lists)
        result = self.core.understanding.merge(brief, {k: v for k, v in extracted.items() if v is not None})
        updates: dict[str, Any] = {}
        if zip_code:
            updates["zip_code"] = zip_code
        for key in ("venue_type", "indoor_outdoor", "budget_covers", "catering_preferences", "photo_video",
                    "special_requests"):
            if values.get(key):
                updates[key] = str(values[key]).strip()
        if values.get("venue_budget"):
            updates["venue_budget"] = _dec(values["venue_budget"])
        new_brief = result.brief.model_copy(update=updates)
        problems = [f"{k.replace('_', ' ')}: {v}" for k, v in result.rejected.items()]
        missing = self.missing_requirements(new_brief)
        new_brief = new_brief.model_copy(update={"workflow_stage": WorkflowStage.EVENT_BRIEF_CONFIRMATION
                                                 if not missing else WorkflowStage.EVENT_REQUIREMENTS})
        self.core.repo.save_event(new_brief)
        return new_brief, problems

    # --------------------------------------------------- full execution
    def _signature(self, brief: EventBrief, board) -> str:
        data = brief.model_dump(mode="json", exclude={"created_at", "status", "workflow_stage"})
        data["board"] = board.signature()
        data["profile"] = board.style_profile.model_dump(mode="json", include={"theme", "color_palette", "flowers",
                                                                               "decor_elements"}) if board.style_profile else None
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]

    async def confirm_brief(self, event_id: str) -> FullPlan:
        brief = self.core.repo.get_event(event_id)
        board = self.core.repo.get_mood_board(event_id)
        if board.style_profile is None or not board.style_profile.confirmed:
            raise UserInputError("Let's finish and confirm your mood board first.")
        missing = self.missing_requirements(brief)
        if missing:
            raise UserInputError("I still need: " + ", ".join(m.replace("_", " ") for m in missing) + ".")
        sig = self._signature(brief, board)
        cached = (board.execution or {}).get("plan_signature") == sig and (board.execution or {}).get("plan_text")
        if brief.workflow_stage in POST_PLAN_STAGES and cached:
            # Same brief confirmed again (double click / repeat): no duplicate agent execution.
            return FullPlan(brief, len(board.selected_images), None, None, [], None, [], [], None,
                            cached_text=board.execution["plan_text"])
        self.set_stage(event_id, WorkflowStage.AGENT_EXECUTION)
        plan = await self.execute(event_id)
        self.set_stage(event_id, WorkflowStage.FINAL_PLAN)
        return plan

    async def execute(self, event_id: str) -> FullPlan:
        c = self.core
        notes: list[str] = []
        core_plan = await c.plan(event_id)  # venue, catering, photography, decor + compatibility, budget, tasks
        brief = c.repo.get_event(event_id)
        want_video = bool(brief.photo_video and "video" in brief.photo_video.lower())
        videographers: list[Vendor] = []
        if want_video:
            try:
                out = await c.discover_vendors(event_id, categories=("videography",))
                videographers = [v for v in out.result.vendors.get("videography", []) if v.shortlisted][:3]
            except UserInputError as exc:
                notes.append(f"Videographer search skipped: {exc}")
        design = await c.execute_design(event_id)  # decorators, florists, planners, lighting, rentals
        budget = combined_budget(core_plan.budget, design.estimate, brief, want_video, videographers)
        compat = list(core_plan.compatibility.results) + list(design.compatibility)
        picks = dict(core_plan.discovery.selections)
        if videographers:
            picks["videography"] = videographers[0]
        drafts, approval = self._all_inquiries(event_id, brief, design, picks)
        board = c.repo.get_mood_board(event_id)
        plan = FullPlan(brief, len(board.selected_images), core_plan, design, videographers, budget, compat,
                        drafts, approval, notes + design.notes)
        return plan

    def _all_inquiries(self, event_id: str, brief: EventBrief, design, picks: dict[str, Vendor]):
        """One approval for every inquiry draft (design vendors + venue, caterer, photographer, videographer)."""
        c = self.core
        style = vendor_style_brief(design.profile)
        details = [x for x in (
            f"Guests: {brief.guest_count}", f"Date: {brief.date}", f"Location: {brief.location}",
            f"Colors: {', '.join(design.profile.color_palette[:4])}" if design.profile.color_palette else None,
            f"Dietary: {', '.join(brief.dietary_requirements)}" if brief.dietary_requirements else None) if x]
        drafts = list(design.inquiries)
        for cat in ("venue", "catering", "photography", "videography"):
            v = picks.get(cat)
            if v is not None:
                drafts.append(c.repo.save_negotiation(draft_design_inquiry(brief, v, style, details)))
        approval = None
        if drafts:
            approval = c._new_approval(
                event_id, ApprovalAction.SEND_INQUIRIES, f"Send {len(drafts)} vendor inquiries",
                [f"To: {n.vendor_name}" for n in drafts]
                + ["Email delivery is not configured: approving marks them ready; nothing is sent automatically."],
                {"negotiation_ids": [n.negotiation_id for n in drafts]}, supersede_key="design_inquiries")
        return drafts, approval

    async def refresh_design(self, event_id: str, changes: dict[str, str]):
        """Style changed after the plan: re-run design matching and rebuild ALL inquiry drafts."""
        c = self.core
        await c.refine_style(event_id, changes)
        await c.studio_action(event_id, "confirm")
        design = await c.execute_design(event_id)
        ctx = c._ctx(event_id)
        picks = ctx.selected_vendors()
        video = [v for v in ctx.vendors.get("videography", []) if v.shortlisted][:1]
        if video:
            picks["videography"] = video[0]
        drafts, approval = self._all_inquiries(event_id, ctx.brief, design, picks)
        design.inquiries, design.approval = drafts, approval
        self.set_stage(event_id, WorkflowStage.PLAN_MODIFICATION, only_from=POST_PLAN_STAGES)
        return design

    def remember_plan(self, event_id: str, text: str) -> None:
        board = self.core.repo.get_mood_board(event_id)
        brief = self.core.repo.get_event(event_id)
        board.execution = {**(board.execution or {}), "plan_signature": self._signature(brief, board),
                           "plan_text": text}
        self.core.repo.save_mood_board(board)

    # ---------------------------------------------------- modifications
    async def cheaper(self, event_id: str, category: str) -> list[Vendor]:
        """Re-rank one category by known price (Places price level / estimate). Unknown prices go last."""
        ctx = self.core._ctx(event_id)
        vendors = [v for v in ctx.vendors.get(category, []) if v.shortlisted and not v.excluded_reason]
        if not vendors:
            raise UserInputError(f"No {category} options on file yet.")
        level = {"PRICE_LEVEL_FREE": 0, "PRICE_LEVEL_INEXPENSIVE": 1, "PRICE_LEVEL_MODERATE": 2,
                 "PRICE_LEVEL_EXPENSIVE": 3, "PRICE_LEVEL_VERY_EXPENSIVE": 4}
        self.set_stage(event_id, WorkflowStage.PLAN_MODIFICATION, only_from=POST_PLAN_STAGES)
        return sorted(vendors, key=lambda v: (v.price_estimate is None and v.price_level is None,
                                              level.get(v.price_level or "", 5),
                                              v.price_estimate or Decimal("1e12")))[:5]

    async def more_venues(self, event_id: str):
        brief = self.core.repo.get_event(event_id)
        tried = [h for h in (brief.other_constraints or []) if h.startswith("venue search:")]
        alt = VENUE_ALTERNATIVES[len(tried) % len(VENUE_ALTERNATIVES)]
        self.core.repo.save_event(brief.model_copy(update={"other_constraints": brief.other_constraints
                                                           + [f"venue search: {alt}"]}))
        out = await self.core.discover_vendors(event_id, categories=("venue",), keywords=[alt])
        self.set_stage(event_id, WorkflowStage.PLAN_MODIFICATION, only_from=POST_PLAN_STAGES)
        return alt, out

    async def different_vendor(self, event_id: str, category: str) -> Vendor:
        ctx = self.core._ctx(event_id)
        current = ctx.selected_vendor(category)
        options = [v for v in ctx.vendors.get(category, []) if v.shortlisted and not v.excluded_reason
                   and (current is None or v.vendor_id != current.vendor_id)]
        if not options:
            raise UserInputError(f"No other {category} options on file. Try `find more {category}`.")
        chosen = options[0]
        self.core.repo.set_selection(event_id, category, chosen.vendor_id)
        self.set_stage(event_id, WorkflowStage.PLAN_MODIFICATION, only_from=POST_PLAN_STAGES)
        return chosen

    async def refresh_after_brief_change(self, event_id: str, fields: list[str]):
        """Guest count / budget / date changed after the plan: re-run budget, checks and tasks only.

        Returns (core compatibility, combined budget across all services, tasks or None).
        """
        from eventos.agents.design_execution import estimate_design

        self.set_stage(event_id, WorkflowStage.PLAN_MODIFICATION, only_from=POST_PLAN_STAGES)
        compat = await self.core.evaluate_compatibility(event_id)
        core_budget = await self.core.budget_report(event_id)
        brief = self.core.repo.get_event(event_id)
        board = self.core.repo.get_mood_board(event_id)
        allocation = allocate(brief.budget)["decor"] if brief.budget else None
        estimate = estimate_design(board.style_profile, brief, allocation) if board.style_profile else None
        want_video = bool(brief.photo_video and "video" in brief.photo_video.lower())
        ctx = self.core._ctx(event_id)
        video = [v for v in ctx.vendors.get("videography", []) if v.shortlisted][:1]
        budget = (combined_budget(core_budget, estimate, brief, want_video, video) if estimate else None)
        tasks = await self.core.tasks(event_id) if "date" in fields else None
        return compat, budget or core_budget, tasks


def is_compatible_summary(results: list[CompatibilityResult]) -> tuple[int, int, int]:
    return (sum(r.status == CompatibilityStatus.CONFLICT for r in results),
            sum(r.status == CompatibilityStatus.NEEDS_VERIFICATION for r in results),
            sum(r.status == CompatibilityStatus.COMPATIBLE for r in results))
