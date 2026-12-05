"""Event Coordination Agent: task graph, deadlines, blocked/overdue detection, conflicts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from eventos.models.event import EventBrief
from eventos.models.task import EventTask, TaskStatus

# key, title, category, depends_on, days before event
WEDDING_TEMPLATE: list[tuple[str, str, str, list[str], int]] = [
    ("confirm_venue", "Confirm venue booking", "venue", [], 180),
    ("book_photography", "Book photographer", "photography", [], 150),
    ("book_catering", "Book caterer", "catering", ["confirm_venue"], 150),
    ("book_decor", "Book florist / decor", "decor", ["confirm_venue"], 120),
    ("book_decorator", "Book decorator / event designer", "decorator", ["confirm_venue"], 140),
    ("confirm_design_scope", "Confirm decor scope split (decorator vs florist)", "decorator",
     ["book_decorator", "book_decor"], 110),
    ("book_lighting_rentals", "Book lighting and rentals", "rentals", ["book_decorator"], 90),
    ("confirm_guest_count", "Confirm final guest count (RSVPs)", "guests", [], 45),
    ("decor_plan", "Finalize decor plan with florist", "decor", ["book_decor", "confirm_venue"], 60),
    ("catering_quantity", "Send final headcount and dietary list to caterer", "catering",
     ["confirm_guest_count", "book_catering"], 30),
    ("final_catering_quote", "Approve final catering quotation", "catering", ["catering_quantity"], 21),
    ("final_floor_plan", "Finalize floor plan", "venue", ["decor_plan", "confirm_guest_count"], 14),
    ("vendor_timeline", "Share day-of timeline with all vendors", "coordination",
     ["confirm_venue", "book_catering", "book_photography", "book_decor", "book_lighting_rentals"], 14),
    ("final_payments", "Pay remaining vendor balances", "budget", ["final_catering_quote", "vendor_timeline"], 7),
]


@dataclass
class CoordinationReport:
    tasks: list[EventTask]
    blocked: list[tuple[EventTask, list[str]]] = field(default_factory=list)
    overdue: list[EventTask] = field(default_factory=list)
    upcoming: list[EventTask] = field(default_factory=list)
    ready: list[EventTask] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)


class CoordinationAgent:
    def generate(self, brief: EventBrief, existing: list[EventTask]) -> list[EventTask]:
        """Create or refresh tasks. Idempotent: keeps existing task ids and statuses."""
        by_key = {t.key: t for t in existing}
        out = []
        for key, title, cat, deps, days in WEDDING_TEMPLATE:
            due = brief.date - timedelta(days=days) if brief.date else None
            if key in by_key:
                out.append(by_key[key].model_copy(update={"due_date": due, "depends_on": deps, "title": title}))
            else:
                out.append(EventTask(event_id=brief.event_id, key=key, title=title, category=cat,
                                     depends_on=deps, due_date=due))
        return out

    def report(self, tasks: list[EventTask], today: date, horizon_days: int = 30) -> CoordinationReport:
        by_key = {t.key: t for t in tasks}
        rep = CoordinationReport(tasks=tasks)
        for t in tasks:
            if t.status in (TaskStatus.DONE, TaskStatus.CANCELLED):
                continue
            open_deps = [d for d in t.depends_on if d in by_key and by_key[d].status != TaskStatus.DONE]
            if open_deps:
                rep.blocked.append((t, open_deps))
            else:
                rep.ready.append(t)
            if t.due_date and t.due_date < today:
                rep.overdue.append(t)
            elif t.due_date and t.due_date <= today + timedelta(days=horizon_days):
                rep.upcoming.append(t)
            for d in t.depends_on:
                dep = by_key.get(d)
                if dep and dep.due_date and t.due_date and dep.due_date > t.due_date:
                    rep.conflicts.append(
                        f"'{t.title}' is due {t.due_date} but depends on '{dep.title}' due {dep.due_date}."
                    )
        return rep

    @staticmethod
    def dependents(tasks: list[EventTask], keys: set[str]) -> set[str]:
        """Transitive closure of tasks depending on ``keys``."""
        result = set(keys)
        changed = True
        while changed:
            changed = False
            for t in tasks:
                if t.key not in result and any(d in result for d in t.depends_on):
                    result.add(t.key)
                    changed = True
        return result

    def affected_by_category(self, tasks: list[EventTask], category: str) -> list[EventTask]:
        roots = {t.key for t in tasks if t.category == category}
        keys = self.dependents(tasks, roots)
        return [t for t in tasks if t.key in keys]
