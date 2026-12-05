"""Event coordination tasks."""

from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import BaseModel, Field

from eventos.models.event import new_id


class TaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


class EventTask(BaseModel):
    task_id: str = Field(default_factory=lambda: new_id("tsk"))
    event_id: str
    key: str  # stable identifier, unique per event (idempotent generation)
    title: str
    category: str
    depends_on: list[str] = Field(default_factory=list)  # task keys
    due_date: date | None = None
    status: TaskStatus = TaskStatus.PENDING
    vendor_id: str | None = None
    notes: list[str] = Field(default_factory=list)
