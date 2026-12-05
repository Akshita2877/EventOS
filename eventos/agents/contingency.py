"""Contingency Management Agent.

Handles a vendor cancellation by re-using the shared event state: original requirements,
the existing shortlist, compatibility rules, the budget engine and the task graph. It only
*proposes* a replacement; applying it requires explicit user approval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from eventos.agents.budget import BudgetAgent, BudgetReport, fmt_usd, money
from eventos.agents.compatibility import CompatibilityEngine, overall_status
from eventos.agents.coordination import CoordinationAgent
from eventos.core.event_context import EventContext
from eventos.models.booking import (
    CancellationEvent,
    CompatibilityResult,
    CompatibilityStatus,
)
from eventos.models.task import EventTask
from eventos.models.vendor import Availability, Vendor


@dataclass
class CandidateAssessment:
    vendor: Vendor
    status: CompatibilityStatus
    cost: Decimal
    cost_basis: str
    cost_delta: Decimal
    availability: str
    reasons: list[str] = field(default_factory=list)
    results: list[CompatibilityResult] = field(default_factory=list)


@dataclass
class ReplacementPlan:
    cancellation: CancellationEvent
    requirements: list[str]
    candidates: list[CandidateAssessment]
    chosen: CandidateAssessment | None
    budget_before: BudgetReport | None
    budget_after: BudgetReport | None
    affected_tasks: list[EventTask]
    steps: list[str]


AVAILABILITY_LABEL = {
    Availability.VENDOR_CONFIRMED: "vendor-confirmed",
    Availability.SIMULATED_AVAILABLE: "available per DEMO data (simulated, unverified)",
    Availability.UNVERIFIED: "UNVERIFIED - must ask vendor",
    Availability.UNAVAILABLE: "unavailable",
}


class ContingencyAgent:
    def __init__(self, engine: CompatibilityEngine, budget: BudgetAgent, coordination: CoordinationAgent):
        self.engine = engine
        self.budget = budget
        self.coordination = coordination

    def build_plan(
        self,
        ctx: EventContext,
        cancellation: CancellationEvent,
        candidates: list[Vendor],
        steps: list[str],
        old_cost: Decimal = Decimal("0"),
        budget_before: BudgetReport | None = None,
    ) -> ReplacementPlan:
        """``old_cost`` / ``budget_before`` must be captured before the cancelled vendor's quote is voided."""
        brief = ctx.brief
        cat = cancellation.category
        selected = ctx.selected_vendors()
        cancelled_vendor = ctx.vendor_by_id(cancellation.vendor_id)

        reqs = [f"{brief.guest_count} guests"]
        if brief.dietary_requirements:
            reqs.append("dietary: " + ", ".join(brief.dietary_requirements))
        if selected.get("venue"):
            reqs.append(f"must work with venue {selected['venue'].name}")
        steps.insert(1, f"2. Retrieved original {cat} requirements from shared event memory: {'; '.join(reqs)}.")
        _ = cancelled_vendor

        def quote_for(vid: str):
            return ctx.active_quote(vid)

        assessments: list[CandidateAssessment] = []
        for v in candidates:
            if v.vendor_id == cancellation.vendor_id:
                continue
            trial = dict(selected)
            trial[cat] = v
            results = self.engine.evaluate(brief, trial)
            relevant = [r for r in results if v.vendor_id in r.vendor_ids]
            status = overall_status(relevant) if relevant else CompatibilityStatus.NEEDS_VERIFICATION
            quote = quote_for(v.vendor_id)
            cost, basis, *_ = self.budget.vendor_cost(v, brief, quote)
            extras = self.budget._extras_for(v, quote, results)
            cost = money(cost + sum(extras.values(), Decimal("0")))
            reasons = [f"{r.status.value}: {r.explanation}" for r in relevant if r.status != CompatibilityStatus.COMPATIBLE]
            if v.excluded_reason:
                status = CompatibilityStatus.CONFLICT
                reasons.insert(0, f"CONFLICT: {v.excluded_reason}")
            assessments.append(
                CandidateAssessment(v, status, cost, basis, money(cost - old_cost),
                                    AVAILABILITY_LABEL[v.availability], reasons, results)
            )
        order = {CompatibilityStatus.COMPATIBLE: 0, CompatibilityStatus.NEEDS_VERIFICATION: 1,
                 CompatibilityStatus.CONFLICT: 2}
        # Feasibility first, then cost impact; relevance only breaks ties.
        assessments.sort(key=lambda a: (order[a.status], a.cost, -a.vendor.relevance_score))
        steps.append(
            f"5-9. Checked {len(assessments)} candidates for capacity, dietary coverage, availability, "
            f"price and venue compatibility."
        )
        chosen = next((a for a in assessments if a.status != CompatibilityStatus.CONFLICT), None)

        budget_after = None
        if brief.budget:
            if chosen:
                after_sel = dict(selected)
                after_sel[cat] = chosen.vendor
                budget_after = self.budget.build_report(brief, after_sel, quote_for, chosen.results)
                steps.append(
                    "10. Recalculated budget: planned vendor total "
                    + (f"${budget_before.planned_vendor_total:,.2f} -> " if budget_before else "")
                    + f"{fmt_usd(budget_after.planned_vendor_total)} (remaining {fmt_usd(budget_after.remaining)})."
                )
        affected = self.coordination.affected_by_category(ctx.tasks, cat)
        steps.append(f"11. Identified {len(affected)} affected tasks: " + ", ".join(t.key for t in affected) + ".")
        steps.append(
            "12-13. Replacement plan prepared; awaiting your approval." if chosen
            else "12. No compatible replacement found; manual sourcing required."
        )
        return ReplacementPlan(cancellation, reqs, assessments, chosen, budget_before, budget_after, affected, steps)
