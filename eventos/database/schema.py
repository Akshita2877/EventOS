"""SQLAlchemy tables.

Every table carries ``event_id`` (the shared-memory key), a few indexed/queryable columns,
and a ``data`` JSON column holding the full validated Pydantic model. The JSON type maps
to JSON/JSONB on PostgreSQL, so the schema migrates without changes.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from eventos.models.event import utcnow


class Base(DeclarativeBase):
    pass


class _Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


def _event_fk() -> Mapped[str]:
    return mapped_column(String(32), ForeignKey("events.event_id"), index=True)


class EventRow(_Timestamps, Base):
    __tablename__ = "events"
    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_type: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)
    # category -> vendor_id currently selected for the plan (proposal, not a booking)
    selections: Mapped[dict] = mapped_column(JSON, default=dict)


class InspirationRow(_Timestamps, Base):
    __tablename__ = "inspiration_profiles"
    profile_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    data: Mapped[dict] = mapped_column(JSON)


class VendorRow(_Timestamps, Base):
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("event_id", "source", "external_id"),)
    vendor_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    category: Mapped[str] = mapped_column(String(32), index=True)
    source: Mapped[str] = mapped_column(String(32))
    external_id: Mapped[str] = mapped_column(String(256))
    data: Mapped[dict] = mapped_column(JSON)


class QuotationRow(_Timestamps, Base):
    __tablename__ = "quotations"
    quote_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    vendor_id: Mapped[str] = mapped_column(String(32), index=True)
    category: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(48))
    data: Mapped[dict] = mapped_column(JSON)


class CompatibilityRow(_Timestamps, Base):
    __tablename__ = "compatibility_evaluations"
    eval_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    batch_id: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


class BudgetRow(_Timestamps, Base):
    __tablename__ = "budget_snapshots"
    snapshot_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    data: Mapped[dict] = mapped_column(JSON)


class NegotiationRow(_Timestamps, Base):
    __tablename__ = "negotiations"
    negotiation_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    vendor_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


class BookingRow(_Timestamps, Base):
    __tablename__ = "bookings"
    booking_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    vendor_id: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(48))
    data: Mapped[dict] = mapped_column(JSON)


class ApprovalRow(_Timestamps, Base):
    __tablename__ = "approvals"
    approval_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    action: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


class TaskRow(_Timestamps, Base):
    __tablename__ = "tasks"
    __table_args__ = (UniqueConstraint("event_id", "key"),)
    task_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


class CancellationRow(_Timestamps, Base):
    __tablename__ = "cancellations"
    cancellation_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    vendor_id: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


class MoodBoardRow(_Timestamps, Base):
    """One persistent mood board per event (Inspiration Studio)."""

    __tablename__ = "mood_boards"
    event_id: Mapped[str] = mapped_column(String(32), ForeignKey("events.event_id"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)


class DiscoveryRoundRow(_Timestamps, Base):
    __tablename__ = "discovery_rounds"
    __table_args__ = (UniqueConstraint("event_id", "round_no"),)
    round_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = _event_fk()
    round_no: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSON)


class AgentRunRow(Base):
    __tablename__ = "agent_runs"
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    module: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SessionRow(_Timestamps, Base):
    """Maps a chat sender (ASI:One user/agent address) to its active event."""

    __tablename__ = "sessions"
    sender: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
