"""Offline end-to-end test of the Agent Chat Protocol path.

Runs the EventOS Planner agent and a client agent in one Bureau on local endpoints (no
Agentverse), sends real ChatMessages through the chat protocol, and prints the replies.

    python scripts/local_chat_test.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from uagents import Agent, Bureau, Context, Protocol  # noqa: E402
from uagents_core.contrib.protocols.chat import (  # noqa: E402
    ChatAcknowledgement,
    ChatMessage,
    TextContent,
    chat_protocol_spec,
)

from eventos.config import get_settings  # noqa: E402
from eventos.core.orchestrator import EventOSCore  # noqa: E402
from eventos.main_agent.agent import create_agent  # noqa: E402

SCRIPT = [
    "I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000.",
    "The date is June 12, 2027. Colors are pastel pink, ivory and sage green. Some guests are vegetarian.",
    "plan everything",
    "simulate caterer cancellation",
]

db = Path(tempfile.mkdtemp()) / "local_chat.db"
os.environ["DATABASE_URL"] = f"sqlite:///{db}"
get_settings.cache_clear()
core = EventOSCore.from_settings(get_settings())

bureau = Bureau(port=8010, endpoint=["http://127.0.0.1:8010/submit"])
eventos = create_agent(core, local_endpoint="http://127.0.0.1:8010/submit", seed="eventos-local-test-seed", port=8010)
client = Agent(name="asi-one-stand-in", seed="eventos-local-client-seed")
proto = Protocol(spec=chat_protocol_spec)
state = {"i": 0, "acks": 0}


async def send_next(ctx: Context):
    if state["i"] >= len(SCRIPT):
        ctx.logger.info(f"DONE: {len(SCRIPT)} messages, {state['acks']} acknowledgements received.")
        os._exit(0)
    text = SCRIPT[state["i"]]
    state["i"] += 1
    print(f"\n>>> USER: {text}\n", flush=True)
    await ctx.send(eventos.address, ChatMessage(content=[TextContent(type="text", text=text)]))


@proto.on_message(ChatMessage)
async def on_reply(ctx: Context, sender: str, msg: ChatMessage):
    await ctx.send(sender, ChatAcknowledgement(acknowledged_msg_id=msg.msg_id))
    print("<<< EVENTOS:\n" + msg.text()[:1500] + ("\n[...truncated]" if len(msg.text()) > 1500 else ""), flush=True)
    await send_next(ctx)


@proto.on_message(ChatAcknowledgement)
async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
    state["acks"] += 1


client.include(proto)


@client.on_event("startup")
async def start(ctx: Context):
    await send_next(ctx)


bureau.add(eventos)
bureau.add(client)

if __name__ == "__main__":
    bureau.run()
