"""Reproducible 12-step EventOS demo, driven through the same MessageHandler the uAgent uses.

    python demo/run_demo.py            # offline: no API calls, demo vendors, deterministic
    python demo/run_demo.py --live     # uses ASI1 / Google Places keys from .env if present

The cancellation step moves the simulated clock to two weeks before the wedding.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eventos.config import get_settings  # noqa: E402
from eventos.core.orchestrator import EventOSCore  # noqa: E402
from eventos.integrations.llm_provider import NullLLMProvider  # noqa: E402
from eventos.integrations.vision_provider import NullVisionProvider  # noqa: E402
from eventos.main_agent.message_handler import MessageHandler  # noqa: E402

STEPS: list[tuple[str, str]] = [
    ("STEP 1 - EVENT CREATION",
     "I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000."),
    ("STEP 1b - MISSING DETAILS",
     "The date is June 12, 2027. Colors are pastel pink, ivory and sage green. Some guests are vegetarian "
     "and gluten-free, and my grandmother uses a wheelchair."),
    ("STEP 2 - INSPIRATION",
     "inspiration: soft romantic garden with blush peonies, garden roses, eucalyptus, candle lanterns and string lights"),
    ("STEP 3 - VENDOR DISCOVERY", "find vendors"),
    ("STEP 4 - COMPATIBILITY", "check compatibility"),
    ("STEP 5 - BUDGET (sample quotes first)", "load sample quotes"),
    ("STEP 5b - BUDGET", "show the budget"),
    ("STEP 6 - QUOTATION COMPARISON", "compare catering quotes"),
    ("STEP 7 - NEGOTIATION", "negotiate catering"),
    ("STEP 8 - APPROVAL (negotiation)", "approve"),
    ("STEP 8b - APPROVAL (booking request)", "book catering"),
    ("STEP 8c - APPROVE BOOKING", "approve {last}"),
    ("STEP 9 - COORDINATION", "show tasks"),
    ("STEP 10/11 - CANCELLATION + RECOVERY", "simulate caterer cancellation"),
    ("STEP 12 - FINAL APPROVAL", "approve {last}"),
    ("FINAL STATE", "status"),
    ("EXECUTION LOG", "history"),
]


async def main(live: bool) -> None:
    db = Path(tempfile.mkdtemp()) / "demo.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db}"
    if not live:
        os.environ["EVENTOS_VENDOR_SOURCE"] = "demo"
    get_settings.cache_clear()
    settings = get_settings()
    overrides = {} if live else {"llm": NullLLMProvider(), "vision": NullVisionProvider(), "places": None}
    core = EventOSCore.from_settings(settings, **overrides)
    handler = MessageHandler(core)
    sender = "demo-user"
    print(f"EventOS demo ({'LIVE integrations where configured' if live else 'OFFLINE, deterministic'}); db={db}\n")

    for title, message in STEPS:
        if "CANCELLATION" in title:
            event = core.repo.get_event(core.repo.get_session_event(sender))
            core._today = event.date - timedelta(days=14)
            core.understanding._today = core._today
            print(f"\n[simulated clock moved to {core._today} - two weeks before the wedding]")
        if "{last}" in message:
            eid = core.repo.get_session_event(sender)
            pending = [a for a in core.repo.list_approvals(eid) if a.status.value == "pending"]
            message = message.format(last=pending[-1].approval_id if pending else "")
        print("=" * 100)
        print(f"{title}\nUSER > {message}\n")
        reply = await handler.handle(sender, message)
        print(re.sub(r"\n{3,}", "\n\n", reply.text))
        print()
    _ = date


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="use ASI1 / Google Places keys from .env")
    asyncio.run(main(ap.parse_args().live))
