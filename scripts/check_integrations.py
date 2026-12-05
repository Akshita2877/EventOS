"""Check every external integration EventOS uses (no secrets are printed).

    python scripts/check_integrations.py
"""

from __future__ import annotations

import base64
import struct
import subprocess
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eventos.config import PROJECT_ROOT, get_settings  # noqa: E402

s = get_settings()
results: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"{type(exc).__name__}: {str(exc)[:120]}"
    results.append((name, ok, detail))


def _png() -> str:
    cols = [(248, 200, 220), (255, 255, 240), (178, 196, 160)]
    rows = b"".join(b"\x00" + b"".join(bytes(cols[(x // 32) % 3]) for x in range(96)) for _ in range(96))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)  # noqa: E731
    png = (b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 96, 96, 8, 2, 0, 0, 0))
           + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


def llm():
    if not s.asi1_api_key:
        return False, "ASI1_API_KEY not set (deterministic fallbacks in use)"
    from eventos.integrations.llm_provider import build_llm_provider
    out = build_llm_provider(s).complete_json("Return JSON {\"ok\": true}.", "ping", max_tokens=200)
    return bool(out.get("ok")), f"model {s.asi1_model} replied"


def vision():
    if not s.asi1_api_key:
        return False, "ASI1_API_KEY not set"
    from eventos.integrations.vision_provider import build_vision_provider
    out = build_vision_provider(s).analyze_image(_png())
    return bool(out.get("colors")), f"colors seen: {', '.join(out.get('colors', [])[:3])}"


def places():
    if not s.google_maps_api_key:
        return False, "GOOGLE_MAPS_API_KEY not set (demo vendors in use)"
    import asyncio

    from eventos.integrations.places_provider import GooglePlacesProvider
    r = asyncio.run(GooglePlacesProvider(s.google_maps_api_key).search("venue", "San Jose, California", ["garden"], 3))
    photos = sum(1 for c in r if c.image_url)
    return bool(r), f"{len(r)} live venues, e.g. {r[0].name if r else '-'}; {photos} with photos"


def images():
    from eventos.integrations.image_search import build_image_provider
    p = build_image_provider(s)
    r = p.search("garden wedding decoration", per_page=5)
    return bool(r), f"{p.label}: {len(r)} images"


def agent():
    up = subprocess.run(["lsof", "-nP", "-iTCP:%d" % s.agent_port, "-sTCP:LISTEN"], capture_output=True, text=True)
    log = PROJECT_ROOT / "agent.log"
    connected = log.exists() and "Mailbox connected" in log.read_text(errors="ignore")
    if not up.stdout.strip():
        return False, f"not running on port {s.agent_port} (start: python -m eventos.main_agent.agent)"
    return True, "running" + ("; mailbox connected (agent.log)" if connected else "; check terminal for mailbox line")


def database():
    from eventos.database.repository import Repository
    Repository(s.database_url)
    return True, s.database_url.split("///")[-1]


for name, fn in [("Agent (uAgent + Agentverse mailbox)", agent), ("Database", database), ("ASI:One LLM", llm),
                 ("ASI:One vision", vision), ("Google Places", places), ("Inspiration images", images)]:
    check(name, fn)

print(f"\nCards enabled: {s.enable_cards} · vendor source: {s.vendor_source} · seed set: {bool(s.agent_seed)}\n")
for name, ok, detail in results:
    print(f"[{'OK ' if ok else 'XX '}] {name:36} {detail}")
sys.exit(0 if all(ok for _, ok, _ in results) else 1)
