"""Budget Management Agent.

Pure, deterministic Decimal arithmetic. No LLM is involved in any calculation, so every
number is reproducible from the stored inputs.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from eventos.models.booking import CompatibilityResult
from eventos.models.event import EventBrief
from eventos.models.quotation import Quotation, QuoteBreakdown, QuoteStatus
from eventos.models.vendor import PriceBasis, Vendor

CENT = Decimal("0.01")
VENDOR_CATEGORIES = ("venue", "catering", "photography", "decor")

# Share of total budget. "contingency" and "other" (attire, music, stationery, ...) are
# reserves that EventOS does not spend on the four managed vendor categories.
DEFAULT_ALLOCATION: dict[str, Decimal] = {
    "venue": Decimal("0.30"),
    "catering": Decimal("0.35"),
    "photography": Decimal("0.12"),
    "decor": Decimal("0.11"),
    "contingency": Decimal("0.07"),
    "other": Decimal("0.05"),
}
RESERVE_CATEGORIES = ("contingency", "other")

# Category benchmarks used ONLY to produce clearly-labeled estimates when no quote or
# published price exists (e.g. live Google Places results, which carry no prices).
BENCHMARK_PER_GUEST = {"venue": Decimal("70"), "catering": Decimal("75"), "decor": Decimal("25")}
BENCHMARK_FLAT = {"photography": Decimal("3500")}
PRICE_LEVEL_MULTIPLIER = {
    "PRICE_LEVEL_FREE": Decimal("0.5"),
    "PRICE_LEVEL_INEXPENSIVE": Decimal("0.7"),
    "PRICE_LEVEL_MODERATE": Decimal("1.0"),
    "PRICE_LEVEL_EXPENSIVE": Decimal("1.4"),
    "PRICE_LEVEL_VERY_EXPENSIVE": Decimal("1.9"),
}


def money(x) -> Decimal:
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt_usd(x) -> str:
    x = money(x)
    return f"{'-' if x < 0 else ''}${abs(x):,.2f}"


def allocate(total: Decimal, shares: dict[str, Decimal] | None = None) -> dict[str, Decimal]:
    """Split ``total`` by shares; the last category absorbs rounding so the sum is exact."""
    shares = shares or DEFAULT_ALLOCATION
    if sum(shares.values()) != Decimal("1"):
        raise ValueError("allocation shares must sum to 1")
    cats = list(shares)
    out = {c: money(total * shares[c]) for c in cats[:-1]}
    out[cats[-1]] = money(total) - sum(out.values())
    return out


def estimate_price(category: str, guest_count: int, price_level: str | None = None) -> Decimal:
    mult = PRICE_LEVEL_MULTIPLIER.get(price_level or "", Decimal("1.0"))
    if category in BENCHMARK_PER_GUEST:
        return money(BENCHMARK_PER_GUEST[category] * guest_count * mult)
    return money(BENCHMARK_FLAT.get(category, Decimal("0")) * mult)


def quote_breakdown(quote: Quotation, guest_count: int | None = None) -> QuoteBreakdown:
    assumptions: list[str] = []
    if quote.per_guest_price is not None:
        guests = guest_count or quote.guest_count_basis
        if not guests:
            raise ValueError(f"quote {quote.quote_id} is per-guest but no guest count is known")
        if quote.guest_count_basis and guest_count and guest_count != quote.guest_count_basis:
            assumptions.append(
                f"Quote was for {quote.guest_count_basis} guests; recalculated for {guest_count}."
            )
        base = money(quote.per_guest_price * guests)
    elif quote.base_price is not None:
        base = money(quote.base_price)
    else:
        raise ValueError(f"quote {quote.quote_id} has no price")
    service = money(base * (quote.service_charge_rate or 0))
    fees: dict[str, Decimal] = {}
    for label, value in (
        ("travel", quote.travel_charge),
        ("setup", quote.setup_charge),
        ("delivery", quote.delivery_charge),
    ):
        if value:
            fees[label] = money(value)
    if quote.overtime_rate_per_hour and quote.expected_overtime_hours:
        fees["overtime"] = money(quote.overtime_rate_per_hour * quote.expected_overtime_hours)
    for label, value in quote.other_fees.items():
        fees[label] = money(value)
    if quote.tax_rate is None:
        tax = Decimal("0.00")
        assumptions.append("Tax not stated on quote; treated as $0 (verify with vendor).")
    else:
        tax = money((base + service) * quote.tax_rate)
    total = base + service + sum(fees.values(), Decimal("0")) + tax
    return QuoteBreakdown(
        quote_id=quote.quote_id,
        base=base,
        service_charge=service,
        fees=fees,
        tax=tax,
        total=money(total),
        deposit=money(quote.deposit_amount) if quote.deposit_amount is not None else None,
        deposit_paid=money(quote.deposit_paid),
        balance_due=money(total - quote.deposit_paid),
        assumptions=assumptions,
    )


@dataclass
class CategoryLine:
    category: str
    allocated: Decimal
    vendor_id: str | None = None
    vendor_name: str | None = None
    cost: Decimal = Decimal("0.00")
    basis: str = "no vendor selected"
    quote_id: str | None = None
    extras: dict[str, Decimal] = field(default_factory=dict)
    deposit_due: Decimal | None = None
    deposit_paid: Decimal = Decimal("0.00")
    notes: list[str] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return money(self.cost + sum(self.extras.values(), Decimal("0")))

    @property
    def variance(self) -> Decimal:
        return money(self.allocated - self.total)

    @property
    def over(self) -> bool:
        return self.total > self.allocated


@dataclass
class Alternative:
    vendor_ids: dict[str, str]
    vendor_names: dict[str, str]
    total: Decimal
    savings: Decimal
    within_budget: bool
    unverified_checks: int = 0  # compatibility checks that still NEED_VERIFICATION


@dataclass
class BudgetReport:
    event_id: str
    currency: str
    total_budget: Decimal
    allocations: dict[str, Decimal]
    lines: list[CategoryLine]
    alternatives: list[Alternative] = field(default_factory=list)

    @property
    def reserves(self) -> Decimal:
        return money(sum((self.allocations[c] for c in RESERVE_CATEGORIES), Decimal("0")))

    @property
    def planned_vendor_total(self) -> Decimal:
        return money(sum((line.total for line in self.lines), Decimal("0")))

    @property
    def remaining(self) -> Decimal:
        return money(self.total_budget - self.planned_vendor_total)

    @property
    def over_budget(self) -> bool:
        return self.planned_vendor_total > self.total_budget

    @property
    def reserves_at_risk(self) -> bool:
        return self.planned_vendor_total > self.total_budget - self.reserves

    @property
    def deposits_due(self) -> Decimal:
        return money(sum((line.deposit_due or Decimal("0") for line in self.lines), Decimal("0")))

    @property
    def deposits_paid(self) -> Decimal:
        return money(sum((line.deposit_paid for line in self.lines), Decimal("0")))

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "currency": self.currency,
            "total_budget": str(self.total_budget),
            "allocations": {k: str(v) for k, v in self.allocations.items()},
            "planned_vendor_total": str(self.planned_vendor_total),
            "remaining": str(self.remaining),
            "over_budget": self.over_budget,
            "reserves_at_risk": self.reserves_at_risk,
            "deposits_due": str(self.deposits_due),
            "deposits_paid": str(self.deposits_paid),
            "lines": [
                {
                    "category": line.category,
                    "allocated": str(line.allocated),
                    "vendor_id": line.vendor_id,
                    "vendor_name": line.vendor_name,
                    "cost": str(line.cost),
                    "extras": {k: str(v) for k, v in line.extras.items()},
                    "total": str(line.total),
                    "variance": str(line.variance),
                    "basis": line.basis,
                    "quote_id": line.quote_id,
                }
                for line in self.lines
            ],
            "alternatives": [
                {"vendors": a.vendor_names, "total": str(a.total), "within_budget": a.within_budget,
                 "unverified_checks": a.unverified_checks}
                for a in self.alternatives
            ],
        }


QuoteLookup = Callable[[str], Quotation | None]
FeasibilityCheck = Callable[[dict[str, Vendor]], tuple[bool, list[CompatibilityResult]]]


class BudgetAgent:
    def vendor_cost(
        self, vendor: Vendor, brief: EventBrief, quote: Quotation | None
    ) -> tuple[Decimal, str, str | None, Decimal | None, Decimal, list[str]]:
        """Return (cost, basis label, quote_id, deposit_due, deposit_paid, notes)."""
        if quote is not None:
            bd = quote_breakdown(quote, brief.guest_count)
            simulated = quote.price_basis == PriceBasis.SIMULATED
            if quote.status == QuoteStatus.COUNTER_OFFER:
                label = "simulated counter-offer" if simulated else "vendor counter-offer"
            elif simulated or quote.status == QuoteStatus.SIMULATED:
                label = "simulated quote (demo)"
            else:
                label = "vendor quote"
            return bd.total, label, quote.quote_id, bd.deposit, bd.deposit_paid, bd.assumptions
        if vendor.price_estimate is not None:
            label = {
                PriceBasis.PUBLISHED: "published price",
                PriceBasis.SIMULATED: "simulated price (demo)",
                PriceBasis.ESTIMATED: "EventOS estimate (not a vendor price)",
            }.get(vendor.price_basis, vendor.price_basis.value)
            return money(vendor.price_estimate), label, None, None, Decimal("0.00"), []
        est = estimate_price(vendor.category.value, brief.guest_count or 0, vendor.price_level)
        return est, "EventOS estimate (not a vendor price)", None, None, Decimal("0.00"), []

    def _extras_for(
        self, vendor: Vendor, quote: Quotation | None, compat: list[CompatibilityResult]
    ) -> dict[str, Decimal]:
        extras: dict[str, Decimal] = {}
        for r in compat:
            if r.cost_vendor_id != vendor.vendor_id or not r.extra_cost:
                continue
            label = r.cost_label or r.rule
            if quote is not None:
                # Don't double count costs the quote already states.
                if label == "overtime" and quote.expected_overtime_hours is not None:
                    continue
                if any(label.split()[0] in k.lower() for k in quote.other_fees):
                    continue
            extras[label] = money(r.extra_cost)
        return extras

    def build_report(
        self,
        brief: EventBrief,
        selected: dict[str, Vendor],
        quote_for: QuoteLookup,
        compat: list[CompatibilityResult],
    ) -> BudgetReport:
        if brief.budget is None:
            raise ValueError("event has no budget")
        allocations = allocate(brief.budget)
        lines = []
        for cat in VENDOR_CATEGORIES:
            line = CategoryLine(category=cat, allocated=allocations[cat])
            vendor = selected.get(cat)
            if vendor is not None:
                quote = quote_for(vendor.vendor_id)
                cost, basis, qid, dep, paid, notes = self.vendor_cost(vendor, brief, quote)
                line.vendor_id, line.vendor_name = vendor.vendor_id, vendor.name
                line.cost, line.basis, line.quote_id = cost, basis, qid
                line.deposit_due, line.deposit_paid, line.notes = dep, paid, notes
                line.extras = self._extras_for(vendor, quote, compat)
            lines.append(line)
        return BudgetReport(
            event_id=brief.event_id,
            currency=brief.currency,
            total_budget=money(brief.budget),
            allocations=allocations,
            lines=lines,
        )

    def find_alternatives(
        self,
        brief: EventBrief,
        report: BudgetReport,
        shortlists: dict[str, list[Vendor]],
        quote_for: QuoteLookup,
        feasible: FeasibilityCheck,
        per_category: int = 3,
        limit: int = 3,
    ) -> list[Alternative]:
        """Bounded search (<= per_category^4 combos) for conflict-free cheaper combinations."""
        pools = []
        for cat in VENDOR_CATEGORIES:
            pool = shortlists.get(cat, [])[:per_category]
            if not pool:
                return []
            pools.append(pool)
        current = report.planned_vendor_total
        found: list[tuple[Decimal, float, Alternative]] = []
        for combo in itertools.product(*pools):
            selection = {v.category.value: v for v in combo}
            ok, compat = feasible(selection)
            if not ok:
                continue
            total = Decimal("0")
            for v in combo:
                quote = quote_for(v.vendor_id)
                total += self.vendor_cost(v, brief, quote)[0]
                total += sum(self._extras_for(v, quote, compat).values(), Decimal("0"))
            total = money(total)
            if total >= current:
                continue
            quality = sum(v.relevance_score for v in combo) / len(combo)
            unverified = sum(1 for r in compat if r.status.value == "NEEDS_VERIFICATION")
            found.append(
                (
                    total,
                    quality,
                    Alternative(
                        vendor_ids={v.category.value: v.vendor_id for v in combo},
                        vendor_names={v.category.value: v.name for v in combo},
                        total=total,
                        savings=money(current - total),
                        within_budget=total <= report.total_budget,
                        unverified_checks=unverified,
                    ),
                )
            )
        # Prefer combos within budget, then fewer unknowns, then higher quality, then lower cost.
        found.sort(key=lambda t: (not t[2].within_budget, t[2].unverified_checks, -t[1], t[0]))
        return [alt for _, _, alt in found[:limit]]
