"""Shared event context: one consistent snapshot of everything known about an event.

All specialized modules read from this snapshot (loaded from the database by event_id)
instead of keeping their own memories.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from eventos.database.repository import NotFoundError, Repository
from eventos.models.approval import Approval, ApprovalStatus
from eventos.models.booking import Booking, BookingStatus, CompatibilityResult
from eventos.models.event import EventBrief, InspirationProfile
from eventos.models.quotation import Quotation, QuoteStatus
from eventos.models.task import EventTask
from eventos.models.vendor import Vendor, VendorCategory

CATEGORIES: tuple[str, ...] = tuple(c.value for c in VendorCategory)
_INACTIVE_QUOTES = {QuoteStatus.VOID, QuoteStatus.SUPERSEDED}


@dataclass
class EventContext:
    brief: EventBrief
    selections: dict[str, str]
    vendors: dict[str, list[Vendor]] = field(default_factory=dict)
    quotes: list[Quotation] = field(default_factory=list)
    bookings: list[Booking] = field(default_factory=list)
    compatibility: list[CompatibilityResult] = field(default_factory=list)
    inspiration: InspirationProfile | None = None
    tasks: list[EventTask] = field(default_factory=list)
    pending_approvals: list[Approval] = field(default_factory=list)

    @property
    def event_id(self) -> str:
        return self.brief.event_id

    def vendor_by_id(self, vendor_id: str) -> Vendor | None:
        for vs in self.vendors.values():
            for v in vs:
                if v.vendor_id == vendor_id:
                    return v
        return None

    def selected_vendor(self, category: str) -> Vendor | None:
        vid = self.selections.get(category)
        return self.vendor_by_id(vid) if vid else None

    def selected_vendors(self) -> dict[str, Vendor]:
        out = {}
        for cat in CATEGORIES:
            v = self.selected_vendor(cat)
            if v is not None:
                out[cat] = v
        return out

    def shortlist(self, category: str) -> list[Vendor]:
        return [v for v in self.vendors.get(category, []) if v.shortlisted and not v.excluded_reason]

    def active_quote(self, vendor_id: str) -> Quotation | None:
        candidates = [
            q for q in self.quotes if q.vendor_id == vendor_id and q.status not in _INACTIVE_QUOTES
        ]
        return candidates[-1] if candidates else None

    def active_booking(self, category: str) -> Booking | None:
        live = [
            b
            for b in self.bookings
            if b.category == category
            and b.status in (BookingStatus.PENDING_VENDOR_CONFIRMATION, BookingStatus.VENDOR_CONFIRMED)
        ]
        return live[-1] if live else None


def load_context(repo: Repository, event_id: str) -> EventContext:
    brief = repo.get_event(event_id)  # raises NotFoundError
    vendors = {cat: repo.list_vendors(event_id, cat) for cat in CATEGORIES}
    return EventContext(
        brief=brief,
        selections=repo.get_selections(event_id),
        vendors=vendors,
        quotes=repo.list_quotes(event_id),
        bookings=repo.list_bookings(event_id),
        compatibility=repo.latest_compatibility(event_id),
        inspiration=repo.latest_inspiration(event_id),
        tasks=repo.list_tasks(event_id),
        pending_approvals=repo.list_approvals(event_id, ApprovalStatus.PENDING),
    )


__all__ = ["EventContext", "load_context", "CATEGORIES", "NotFoundError"]
