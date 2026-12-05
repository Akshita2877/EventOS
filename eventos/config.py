"""Runtime configuration loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = PROJECT_ROOT / "demo"

load_dotenv(PROJECT_ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    asi1_api_key: str | None
    asi1_model: str
    asi1_base_url: str
    google_maps_api_key: str | None
    agentverse_api_key: str | None
    agent_seed: str | None
    agent_port: int
    database_url: str
    vendor_source: str  # "auto" | "demo" | "google"
    enable_cards: bool
    llm_timeout_s: float
    pixabay_api_key: str | None = None
    image_provider: str = "auto"  # "auto" (Pixabay if key, else Openverse) | "pixabay" | "openverse"

    @property
    def llm_enabled(self) -> bool:
        return bool(self.asi1_api_key)

    @property
    def places_enabled(self) -> bool:
        return bool(self.google_maps_api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    vendor_source = os.getenv("EVENTOS_VENDOR_SOURCE", "auto").strip().lower()
    if vendor_source not in {"auto", "demo", "google"}:
        vendor_source = "auto"
    return Settings(
        asi1_api_key=os.getenv("ASI1_API_KEY") or None,
        asi1_model=os.getenv("ASI1_MODEL", "asi1"),
        asi1_base_url="https://api.asi1.ai/v1",
        google_maps_api_key=os.getenv("GOOGLE_MAPS_API_KEY") or None,
        agentverse_api_key=os.getenv("AGENTVERSE_API_KEY") or None,
        agent_seed=os.getenv("AGENT_SEED") or None,
        agent_port=int(os.getenv("AGENT_PORT", "8001")),
        database_url=os.getenv("DATABASE_URL", f"sqlite:///{PROJECT_ROOT / 'eventos.db'}"),
        vendor_source=vendor_source,
        enable_cards=_bool("EVENTOS_ENABLE_CARDS", False),
        llm_timeout_s=float(os.getenv("EVENTOS_LLM_TIMEOUT_S", "25")),
        pixabay_api_key=os.getenv("PIXABAY_API_KEY") or None,
        image_provider=(os.getenv("EVENTOS_IMAGE_PROVIDER", "auto").strip().lower() or "auto"),
    )
