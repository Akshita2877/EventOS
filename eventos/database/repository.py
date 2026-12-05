"""Repository: the only place that reads/writes the shared event memory."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from eventos.database.schema import (
    AgentRunRow,
    ApprovalRow,
    BookingRow,
    BudgetRow,
    CancellationRow,
    CompatibilityRow,
    DiscoveryRoundRow,
    EventRow,
    InspirationRow,
    MoodBoardRow,
    NegotiationRow,
    QuotationRow,
    SessionRow,
    TaskRow,
    VendorRow,
)
from eventos.database.session import init_db
from eventos.models.approval import Approval, ApprovalStatus
from eventos.models.booking import (
    AgentRun,
    Booking,
    CancellationEvent,
    CompatibilityResult,
    Negotiation,
)
from eventos.models.event import EventBrief, InspirationProfile, new_id, utcnow
from eventos.models.inspiration_studio import DiscoveryRound, MoodBoard
from eventos.models.quotation import Quotation
from eventos.models.task import EventTask
from eventos.models.vendor import Vendor


class NotFoundError(LookupError):
    pass


def _dump(model) -> dict:
    return model.model_dump(mode="json")


class Repository:
    def __init__(self, database_url: str):
        self._sessions: sessionmaker = init_db(database_url)

    @contextmanager
    def _tx(self) -> Iterator[Session]:
        session = self._sessions()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # ------------------------------------------------------------------ events
    def save_event(self, brief: EventBrief) -> EventBrief:
        with self._tx() as s:
            row = s.get(EventRow, brief.event_id)
            if row is None:
                row = EventRow(event_id=brief.event_id, selections={})
                s.add(row)
            row.event_type = brief.event_type.value if brief.event_type else None
            row.status = brief.status.value
            row.data = _dump(brief)
        return brief

    def get_event(self, event_id: str) -> EventBrief:
        with self._tx() as s:
            row = s.get(EventRow, event_id)
            if row is None:
                raise NotFoundError(f"event {event_id} not found")
            return EventBrief.model_validate(row.data)

    def event_exists(self, event_id: str) -> bool:
        with self._tx() as s:
            return s.get(EventRow, event_id) is not None

    def get_selections(self, event_id: str) -> dict[str, str]:
        with self._tx() as s:
            row = s.get(EventRow, event_id)
            if row is None:
                raise NotFoundError(f"event {event_id} not found")
            return dict(row.selections or {})

    def set_selection(self, event_id: str, category: str, vendor_id: str | None) -> None:
        with self._tx() as s:
            row = s.get(EventRow, event_id)
            if row is None:
                raise NotFoundError(f"event {event_id} not found")
            selections = dict(row.selections or {})
            if vendor_id is None:
                selections.pop(category, None)
            else:
                selections[category] = vendor_id
            row.selections = selections

    # ------------------------------------------------------------- inspiration
    def save_inspiration(self, profile: InspirationProfile) -> InspirationProfile:
        with self._tx() as s:
            s.merge(
                InspirationRow(
                    profile_id=profile.profile_id, event_id=profile.event_id, data=_dump(profile)
                )
            )
        return profile

    def latest_inspiration(self, event_id: str) -> InspirationProfile | None:
        with self._tx() as s:
            row = s.scalars(
                select(InspirationRow)
                .where(InspirationRow.event_id == event_id)
                .order_by(InspirationRow.created_at.desc())
            ).first()
            return InspirationProfile.model_validate(row.data) if row else None

    # ----------------------------------------------------------------- vendors
    def upsert_vendor(self, vendor: Vendor) -> Vendor:
        """Idempotent on (event_id, source, external_id): re-discovery keeps the vendor_id."""
        with self._tx() as s:
            row = s.scalars(
                select(VendorRow).where(
                    VendorRow.event_id == vendor.event_id,
                    VendorRow.source == vendor.source.value,
                    VendorRow.external_id == vendor.external_id,
                )
            ).first()
            if row is not None:
                vendor = vendor.model_copy(update={"vendor_id": row.vendor_id})
            else:
                row = VendorRow(
                    vendor_id=vendor.vendor_id,
                    event_id=vendor.event_id,
                    source=vendor.source.value,
                    external_id=vendor.external_id,
                )
                s.add(row)
            row.category = vendor.category.value
            row.data = _dump(vendor)
        return vendor

    def get_vendor(self, vendor_id: str) -> Vendor:
        with self._tx() as s:
            row = s.get(VendorRow, vendor_id)
            if row is None:
                raise NotFoundError(f"vendor {vendor_id} not found")
            return Vendor.model_validate(row.data)

    def list_vendors(self, event_id: str, category: str | None = None) -> list[Vendor]:
        with self._tx() as s:
            q = select(VendorRow).where(VendorRow.event_id == event_id)
            if category:
                q = q.where(VendorRow.category == category)
            vendors = [Vendor.model_validate(r.data) for r in s.scalars(q)]
        return sorted(vendors, key=lambda v: v.relevance_score, reverse=True)

    # -------------------------------------------------------------- quotations
    def save_quote(self, quote: Quotation) -> Quotation:
        with self._tx() as s:
            s.merge(
                QuotationRow(
                    quote_id=quote.quote_id,
                    event_id=quote.event_id,
                    vendor_id=quote.vendor_id,
                    category=quote.category.value,
                    status=quote.status.value,
                    data=_dump(quote),
                )
            )
        return quote

    def get_quote(self, quote_id: str) -> Quotation:
        with self._tx() as s:
            row = s.get(QuotationRow, quote_id)
            if row is None:
                raise NotFoundError(f"quote {quote_id} not found")
            return Quotation.model_validate(row.data)

    def list_quotes(
        self, event_id: str, category: str | None = None, vendor_id: str | None = None
    ) -> list[Quotation]:
        with self._tx() as s:
            q = select(QuotationRow).where(QuotationRow.event_id == event_id)
            if category:
                q = q.where(QuotationRow.category == category)
            if vendor_id:
                q = q.where(QuotationRow.vendor_id == vendor_id)
            q = q.order_by(QuotationRow.created_at)
            return [Quotation.model_validate(r.data) for r in s.scalars(q)]

    # ----------------------------------------------------------- compatibility
    def save_compatibility(self, results: list[CompatibilityResult]) -> str:
        batch_id = new_id("cb")
        with self._tx() as s:
            for r in results:
                s.add(
                    CompatibilityRow(
                        eval_id=r.eval_id,
                        event_id=r.event_id,
                        batch_id=batch_id,
                        status=r.status.value,
                        data=_dump(r),
                    )
                )
        return batch_id

    def latest_compatibility(self, event_id: str) -> list[CompatibilityResult]:
        with self._tx() as s:
            latest = s.scalars(
                select(CompatibilityRow)
                .where(CompatibilityRow.event_id == event_id)
                .order_by(CompatibilityRow.created_at.desc())
            ).first()
            if latest is None:
                return []
            rows = s.scalars(
                select(CompatibilityRow).where(CompatibilityRow.batch_id == latest.batch_id)
            )
            return [CompatibilityResult.model_validate(r.data) for r in rows]

    # ------------------------------------------------------------------ budget
    def save_budget_snapshot(self, event_id: str, report: dict[str, Any]) -> str:
        snapshot_id = new_id("bud")
        with self._tx() as s:
            s.add(BudgetRow(snapshot_id=snapshot_id, event_id=event_id, data=report))
        return snapshot_id

    def latest_budget_snapshot(self, event_id: str) -> dict[str, Any] | None:
        with self._tx() as s:
            row = s.scalars(
                select(BudgetRow)
                .where(BudgetRow.event_id == event_id)
                .order_by(BudgetRow.created_at.desc())
            ).first()
            return dict(row.data) if row else None

    # ------------------------------------------------------------ negotiations
    def save_negotiation(self, neg: Negotiation) -> Negotiation:
        with self._tx() as s:
            s.merge(
                NegotiationRow(
                    negotiation_id=neg.negotiation_id,
                    event_id=neg.event_id,
                    vendor_id=neg.vendor_id,
                    status=neg.status.value,
                    data=_dump(neg),
                )
            )
        return neg

    def get_negotiation(self, negotiation_id: str) -> Negotiation:
        with self._tx() as s:
            row = s.get(NegotiationRow, negotiation_id)
            if row is None:
                raise NotFoundError(f"negotiation {negotiation_id} not found")
            return Negotiation.model_validate(row.data)

    def list_negotiations(self, event_id: str) -> list[Negotiation]:
        with self._tx() as s:
            rows = s.scalars(
                select(NegotiationRow)
                .where(NegotiationRow.event_id == event_id)
                .order_by(NegotiationRow.created_at)
            )
            return [Negotiation.model_validate(r.data) for r in rows]

    # ---------------------------------------------------------------- bookings
    def save_booking(self, booking: Booking) -> Booking:
        with self._tx() as s:
            s.merge(
                BookingRow(
                    booking_id=booking.booking_id,
                    event_id=booking.event_id,
                    vendor_id=booking.vendor_id,
                    category=booking.category,
                    status=booking.status.value,
                    data=_dump(booking),
                )
            )
        return booking

    def list_bookings(self, event_id: str, category: str | None = None) -> list[Booking]:
        with self._tx() as s:
            q = select(BookingRow).where(BookingRow.event_id == event_id)
            if category:
                q = q.where(BookingRow.category == category)
            q = q.order_by(BookingRow.created_at)
            return [Booking.model_validate(r.data) for r in s.scalars(q)]

    # --------------------------------------------------------------- approvals
    def new_approval_id(self) -> str:
        with self._tx() as s:
            while True:
                candidate = secrets.token_hex(2).upper()
                if s.get(ApprovalRow, candidate) is None:
                    return candidate

    def save_approval(self, approval: Approval) -> Approval:
        with self._tx() as s:
            s.merge(
                ApprovalRow(
                    approval_id=approval.approval_id,
                    event_id=approval.event_id,
                    action=approval.action.value,
                    status=approval.status.value,
                    data=_dump(approval),
                )
            )
        return approval

    def get_approval(self, approval_id: str) -> Approval:
        with self._tx() as s:
            row = s.get(ApprovalRow, approval_id.upper())
            if row is None:
                raise NotFoundError(f"approval {approval_id} not found")
            return Approval.model_validate(row.data)

    def list_approvals(self, event_id: str, status: ApprovalStatus | None = None) -> list[Approval]:
        with self._tx() as s:
            q = select(ApprovalRow).where(ApprovalRow.event_id == event_id)
            if status:
                q = q.where(ApprovalRow.status == status.value)
            q = q.order_by(ApprovalRow.created_at)
            return [Approval.model_validate(r.data) for r in s.scalars(q)]

    # ------------------------------------------------------------------- tasks
    def upsert_task(self, task: EventTask) -> EventTask:
        """Idempotent on (event_id, key)."""
        with self._tx() as s:
            row = s.scalars(
                select(TaskRow).where(TaskRow.event_id == task.event_id, TaskRow.key == task.key)
            ).first()
            if row is not None:
                task = task.model_copy(update={"task_id": row.task_id})
            else:
                row = TaskRow(task_id=task.task_id, event_id=task.event_id, key=task.key)
                s.add(row)
            row.status = task.status.value
            row.data = _dump(task)
        return task

    def get_task_by_key(self, event_id: str, key: str) -> EventTask | None:
        with self._tx() as s:
            row = s.scalars(
                select(TaskRow).where(TaskRow.event_id == event_id, TaskRow.key == key)
            ).first()
            return EventTask.model_validate(row.data) if row else None

    def list_tasks(self, event_id: str) -> list[EventTask]:
        with self._tx() as s:
            rows = s.scalars(
                select(TaskRow).where(TaskRow.event_id == event_id).order_by(TaskRow.created_at)
            )
            return [EventTask.model_validate(r.data) for r in rows]

    # ----------------------------------------------------------- cancellations
    def save_cancellation(self, c: CancellationEvent) -> CancellationEvent:
        with self._tx() as s:
            s.merge(
                CancellationRow(
                    cancellation_id=c.cancellation_id,
                    event_id=c.event_id,
                    vendor_id=c.vendor_id,
                    status=c.status.value,
                    data=_dump(c),
                )
            )
        return c

    def get_cancellation(self, cancellation_id: str) -> CancellationEvent:
        with self._tx() as s:
            row = s.get(CancellationRow, cancellation_id)
            if row is None:
                raise NotFoundError(f"cancellation {cancellation_id} not found")
            return CancellationEvent.model_validate(row.data)

    def list_cancellations(self, event_id: str) -> list[CancellationEvent]:
        with self._tx() as s:
            rows = s.scalars(
                select(CancellationRow)
                .where(CancellationRow.event_id == event_id)
                .order_by(CancellationRow.created_at)
            )
            return [CancellationEvent.model_validate(r.data) for r in rows]

    # ------------------------------------------------------ inspiration studio
    def get_mood_board(self, event_id: str) -> MoodBoard:
        with self._tx() as s:
            row = s.get(MoodBoardRow, event_id)
            return MoodBoard.model_validate(row.data) if row else MoodBoard(event_id=event_id)

    def save_mood_board(self, board: MoodBoard) -> MoodBoard:
        board = board.model_copy(update={"updated_at": utcnow()})
        with self._tx() as s:
            row = s.get(MoodBoardRow, board.event_id)
            if row is None:
                s.add(MoodBoardRow(event_id=board.event_id, data=_dump(board)))
            else:
                row.data = _dump(board)
        return board

    def save_round(self, rnd: DiscoveryRound) -> DiscoveryRound:
        with self._tx() as s:
            s.merge(DiscoveryRoundRow(round_id=rnd.round_id, event_id=rnd.event_id,
                                      round_no=rnd.round_no, data=_dump(rnd)))
        return rnd

    def get_round(self, event_id: str, round_no: int) -> DiscoveryRound | None:
        with self._tx() as s:
            row = s.scalars(select(DiscoveryRoundRow).where(
                DiscoveryRoundRow.event_id == event_id, DiscoveryRoundRow.round_no == round_no)).first()
            return DiscoveryRound.model_validate(row.data) if row else None

    def list_rounds(self, event_id: str) -> list[DiscoveryRound]:
        with self._tx() as s:
            rows = s.scalars(select(DiscoveryRoundRow).where(DiscoveryRoundRow.event_id == event_id)
                             .order_by(DiscoveryRoundRow.round_no))
            return [DiscoveryRound.model_validate(r.data) for r in rows]

    # -------------------------------------------------------------- agent runs
    def record_run(self, run: AgentRun) -> AgentRun:
        with self._tx() as s:
            s.add(
                AgentRunRow(
                    run_id=run.run_id,
                    event_id=run.event_id,
                    module=run.module,
                    action=run.action,
                    status=run.status.value,
                    attempts=run.attempts,
                    duration_ms=run.duration_ms,
                    error=run.error,
                    data=_dump(run),
                    started_at=run.started_at,
                )
            )
        return run

    def list_runs(self, event_id: str) -> list[AgentRun]:
        with self._tx() as s:
            rows = s.scalars(
                select(AgentRunRow)
                .where(AgentRunRow.event_id == event_id)
                .order_by(AgentRunRow.started_at)
            )
            return [AgentRun.model_validate(r.data) for r in rows]

    # ---------------------------------------------------------------- sessions
    def get_session_event(self, sender: str) -> str | None:
        with self._tx() as s:
            row = s.get(SessionRow, sender)
            return row.event_id if row else None

    def set_session_event(self, sender: str, event_id: str | None) -> None:
        with self._tx() as s:
            row = s.get(SessionRow, sender)
            if row is None:
                s.add(SessionRow(sender=sender, event_id=event_id))
            else:
                row.event_id = event_id
