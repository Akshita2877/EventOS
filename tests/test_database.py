from decimal import Decimal

import pytest

from eventos.database.repository import NotFoundError, Repository
from eventos.models.approval import Approval, ApprovalAction, ApprovalStatus
from eventos.models.event import EventBrief, EventType
from eventos.models.task import EventTask, TaskStatus
from eventos.models.vendor import DataSource, Vendor, VendorCategory


def _event(repo: Repository) -> EventBrief:
    return repo.save_event(EventBrief(event_type=EventType.WEDDING, location="San Jose, California",
                                      guest_count=150, budget=Decimal("35000")))


def test_event_roundtrip_and_update(repo):
    e = _event(repo)
    loaded = repo.get_event(e.event_id)
    assert loaded.budget == Decimal("35000") and loaded.location == "San Jose, California"
    repo.save_event(loaded.model_copy(update={"guest_count": 160}))
    assert repo.get_event(e.event_id).guest_count == 160


def test_persists_across_repository_instances(db_url):
    e = _event(Repository(db_url))
    assert Repository(db_url).get_event(e.event_id).guest_count == 150


def test_missing_event_raises(repo):
    with pytest.raises(NotFoundError):
        repo.get_event("evt_nope")


def test_vendor_upsert_is_idempotent(repo):
    e = _event(repo)
    v = Vendor(event_id=e.event_id, name="X (DEMO)", category=VendorCategory.VENUE, source=DataSource.DEMO,
               external_id="demo-x")
    first = repo.upsert_vendor(v)
    again = repo.upsert_vendor(v.model_copy(update={"vendor_id": "ven_other", "rating": 4.0}))
    assert again.vendor_id == first.vendor_id
    vendors = repo.list_vendors(e.event_id)
    assert len(vendors) == 1 and vendors[0].rating == 4.0


def test_task_upsert_by_key(repo):
    e = _event(repo)
    t = repo.upsert_task(EventTask(event_id=e.event_id, key="confirm_venue", title="Confirm", category="venue"))
    repo.upsert_task(EventTask(event_id=e.event_id, key="confirm_venue", title="Confirm", category="venue",
                               status=TaskStatus.DONE))
    tasks = repo.list_tasks(e.event_id)
    assert len(tasks) == 1 and tasks[0].task_id == t.task_id and tasks[0].status == TaskStatus.DONE


def test_approvals_and_sessions(repo):
    e = _event(repo)
    aid = repo.new_approval_id()
    repo.save_approval(Approval(approval_id=aid, event_id=e.event_id, action=ApprovalAction.BOOK_VENDOR,
                                summary="Book"))
    assert repo.get_approval(aid.lower()).summary == "Book"
    assert len(repo.list_approvals(e.event_id, ApprovalStatus.PENDING)) == 1
    repo.set_session_event("agent1qsender", e.event_id)
    assert repo.get_session_event("agent1qsender") == e.event_id
    assert repo.get_session_event("unknown") is None


def test_selections(repo):
    e = _event(repo)
    repo.set_selection(e.event_id, "venue", "ven_1")
    assert repo.get_selections(e.event_id) == {"venue": "ven_1"}
    repo.set_selection(e.event_id, "venue", None)
    assert repo.get_selections(e.event_id) == {}
