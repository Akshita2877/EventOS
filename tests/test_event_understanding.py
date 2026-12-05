from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from eventos.agents.event_understanding import (
    EventUnderstandingAgent,
    rule_based_extract,
)
from eventos.integrations.llm_provider import LLMError, LLMProvider, NullLLMProvider
from eventos.models.event import EventBrief, EventStatus, EventType

from .conftest import TODAY

DEMO_PROMPT = "I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000."


def agent(llm=None):
    return EventUnderstandingAgent(llm or NullLLMProvider(), today=TODAY)


def test_extracts_demo_prompt():
    r = agent().understand(DEMO_PROMPT)
    b = r.brief
    assert b.event_type == EventType.WEDDING
    assert b.location == "San Jose, California"
    assert b.guest_count == 150
    assert b.budget == Decimal("35000")
    assert b.currency == "USD"
    assert b.theme == "romantic garden"
    assert r.mode == "rules"


def test_missing_date_is_asked_and_status_needs_info():
    r = agent().understand(DEMO_PROMPT)
    assert r.missing_fields == ["date"]
    assert any("date" in q for q in r.questions)
    assert r.brief.status == EventStatus.NEEDS_INFO


def test_follow_up_completes_without_repeating():
    a = agent()
    first = a.understand(DEMO_PROMPT).brief
    second = a.understand("The date is June 12, 2027 and colors are pastel pink, ivory and sage green", first)
    b = second.brief
    assert b.event_id == first.event_id
    assert b.guest_count == 150  # kept from the first message
    assert b.date == date(2027, 6, 12)
    assert b.color_palette == ["pastel pink", "ivory", "sage green"]
    assert second.missing_fields == []
    assert b.status == EventStatus.PLANNING
    assert set(second.updated_fields) == {"date", "color_palette"}


def test_past_date_rejected():
    r = agent().understand("wedding in San Jose on 2020-01-01 for 100 guests, budget $20k")
    assert r.brief.date is None
    assert "date" in r.rejected


@pytest.mark.parametrize("text,budget", [("budget 40k", 40000), ("$1,200 budget", 1200), ("35000 USD", 35000)])
def test_budget_formats(text, budget):
    assert rule_based_extract(text)["budget"] == Decimal(budget)


def test_validation_rejects_bad_values():
    with pytest.raises(ValidationError):
        EventBrief(guest_count=0)
    with pytest.raises(ValidationError):
        EventBrief(budget=Decimal("-5"))
    with pytest.raises(ValidationError):
        EventBrief(currency="dollars")
    r = agent().merge(None, {"guest_count": -3, "location": "Austin, Texas"})
    assert "guest_count" in r.rejected and r.brief.location == "Austin, Texas"


class FlakyLLM(LLMProvider):
    @property
    def available(self):
        return True

    def complete(self, system, user, max_tokens=800):
        raise LLMError("boom")


class FakeLLM(LLMProvider):
    @property
    def available(self):
        return True

    def complete(self, system, user, max_tokens=800):
        return '{"event_type": "wedding", "location": "San Jose, California", "guest_count": 150, "budget": 35000, "date": "2027-06-12"}'


def test_llm_failure_falls_back_and_is_marked_degraded():
    r = agent(FlakyLLM()).understand(DEMO_PROMPT)
    assert r.brief.guest_count == 150
    assert r.degraded_reason and "deterministic" in r.degraded_reason


def test_llm_result_is_validated_and_merged():
    r = agent(FakeLLM()).understand("anything")
    assert r.mode == "llm+rules"
    assert r.brief.date == date(2027, 6, 12)
    assert r.missing_fields == []
