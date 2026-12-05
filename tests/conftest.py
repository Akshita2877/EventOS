from __future__ import annotations

import json
from datetime import date

import pytest

from eventos.config import DEMO_DIR, Settings
from eventos.core.orchestrator import EventOSCore
from eventos.database.repository import Repository
from eventos.integrations.email_provider import SimulatedEmailProvider
from eventos.integrations.llm_provider import NullLLMProvider
from eventos.integrations.places_provider import DemoVendorProvider
from eventos.integrations.vision_provider import NullVisionProvider

TODAY = date(2026, 12, 5)


def make_settings(db_url: str, **kw) -> Settings:
    base = dict(
        asi1_api_key=None, asi1_model="asi1", asi1_base_url="https://api.asi1.ai/v1",
        google_maps_api_key=None, agentverse_api_key=None, agent_seed="test-seed", agent_port=8001,
        database_url=db_url, vendor_source="demo", enable_cards=False, llm_timeout_s=5,
    )
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def db_url(tmp_path) -> str:
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture
def repo(db_url) -> Repository:
    return Repository(db_url)


def build_core(db_url: str, today: date = TODAY, **overrides) -> EventOSCore:
    kwargs = dict(
        repo=Repository(db_url), llm=NullLLMProvider(), vision=NullVisionProvider(),
        demo_provider=DemoVendorProvider(), places=None, email=SimulatedEmailProvider(),
        settings=make_settings(db_url), today=today,
    )
    kwargs.update(overrides)
    return EventOSCore(**kwargs)


@pytest.fixture
def core(db_url) -> EventOSCore:
    return build_core(db_url)


@pytest.fixture
def sample_event_data() -> dict:
    with open(DEMO_DIR / "sample_event.json") as f:
        data = json.load(f)
    data.pop("_notice")
    return data


@pytest.fixture
def event_id(core, sample_event_data) -> str:
    return core.create_event_from_dict(sample_event_data).event_id
