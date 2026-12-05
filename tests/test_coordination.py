from datetime import date

from eventos.agents.coordination import CoordinationAgent
from eventos.models.event import EventBrief
from eventos.models.task import EventTask, TaskStatus

BRIEF = EventBrief(date=date(2027, 6, 12), guest_count=150)


def test_generation_is_idempotent_and_dated():
    agent = CoordinationAgent()
    tasks = agent.generate(BRIEF, [])
    assert len(tasks) == 11
    venue = next(t for t in tasks if t.key == "confirm_venue")
    assert venue.due_date == date(2026, 12, 14)
    done = venue.model_copy(update={"status": TaskStatus.DONE})
    again = agent.generate(BRIEF, [done] + [t for t in tasks if t.key != "confirm_venue"])
    kept = next(t for t in again if t.key == "confirm_venue")
    assert kept.task_id == venue.task_id and kept.status == TaskStatus.DONE


def test_dependencies_block_until_done():
    agent = CoordinationAgent()
    tasks = agent.generate(BRIEF, [])
    rep = agent.report(tasks, date(2026, 12, 5))
    blocked = {t.key: deps for t, deps in rep.blocked}
    assert blocked["decor_plan"] == ["book_decor", "confirm_venue"]
    assert "confirm_venue" in {t.key for t in rep.ready}
    assert "confirm_venue" in {t.key for t in rep.upcoming}


def test_overdue_and_conflict_detection():
    agent = CoordinationAgent()
    a = EventTask(event_id="e", key="a", title="A", category="x", due_date=date(2027, 1, 10))
    b = EventTask(event_id="e", key="b", title="B", category="x", depends_on=["a"], due_date=date(2027, 1, 1))
    rep = agent.report([a, b], date(2027, 1, 5))
    assert [t.key for t in rep.overdue] == ["b"]
    assert rep.conflicts and "depends on 'A'" in rep.conflicts[0]


def test_affected_by_category_is_transitive():
    agent = CoordinationAgent()
    tasks = agent.generate(BRIEF, [])
    keys = {t.key for t in agent.affected_by_category(tasks, "catering")}
    assert {"book_catering", "catering_quantity", "final_catering_quote", "vendor_timeline", "final_payments"} <= keys
    assert "book_photography" not in keys
