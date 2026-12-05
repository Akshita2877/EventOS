"""EventOS Planner Agent: the uAgent that ASI:One talks to over the Agent Chat Protocol.

Run:  python -m eventos.main_agent.agent

Follows the pattern in the Fetch.ai Innovation Lab "ASI-compatible uAgents" guide
(uagents==0.25.5, AgentChatProtocol 0.3.0): mailbox=True, publish_agent_details=True,
Protocol(spec=chat_protocol_spec), include(..., publish_manifest=True).
"""

from __future__ import annotations

import json
import logging
import sys
from urllib.parse import urlparse
from uuid import uuid4

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    MetadataContent,
    ResourceContent,
    StartSessionContent,
    TextContent,
    chat_protocol_spec,
)
from uagents_core.contrib.protocols.chat.cards import (
    create_card_content,
    extract_card_response,
)

from eventos.config import PROJECT_ROOT, get_settings
from eventos.core.orchestrator import EventOSCore
from eventos.integrations.vision_provider import ImageRef
from eventos.main_agent.message_handler import MessageHandler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("eventos.agent")

AGENT_NAME = "EventOS Planner"
DESCRIPTION = (
    "Autonomous wedding & event planner: builds an event brief, finds venues, caterers, photographers "
    "and florists, checks vendor compatibility, manages budget and quotes, drafts negotiations, tracks "
    "tasks and recovers from vendor cancellations - always asking approval before commitments."
)


# Shown on the Agentverse profile as example prompts (AgentProfile.starter_prompts).
STARTER_PROMPTS = [
    "I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000.",
    "use sample event",
    "plan everything",
    "simulate caterer cancellation",
]


def _json_selection(text: str) -> dict | None:
    """Some clients send a card click as JSON inside TextContent (backwards compatibility)."""
    t = text.strip()
    if not (t.startswith("{") and t.endswith("}")):
        return None
    try:
        data = json.loads(t)
    except ValueError:
        return None
    if isinstance(data, dict) and "action" in data:
        return data
    if isinstance(data, dict) and isinstance(data.get("selection"), dict):
        return data["selection"]
    return None


IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic")
URL_METADATA_KEYS = ("url", "uri", "source", "image_url")  # per the Innovation Lab image-agent example


def _image_ref(resource, resource_id) -> ImageRef | None:
    meta = resource.metadata or {}
    mime = meta.get("mime_type") or meta.get("mimeType") or ""
    uri = resource.uri or ""
    looks_like_image = mime.startswith("image/") or uri.lower().split("?")[0].endswith(IMAGE_EXTENSIONS)
    if urlparse(uri).scheme in ("http", "https") and urlparse(uri).netloc:
        return ImageRef(uri, str(resource_id), mime or None) if looks_like_image or not mime else None
    for key in URL_METADATA_KEYS:
        alt = meta.get(key, "")
        if urlparse(alt).scheme in ("http", "https") and urlparse(alt).netloc:
            return ImageRef(alt, str(resource_id), mime or None)
    if uri and (looks_like_image or not mime):  # e.g. agent-storage:// reference
        return ImageRef(uri, str(resource_id), mime or None)
    return None


def parse_incoming(msg: ChatMessage) -> tuple[str, dict | None, list[ImageRef], bool]:
    """Extract (text, card selection, images, session_started) from a ChatMessage."""
    text_parts: list[str] = []
    selection: dict | None = None
    images: list[ImageRef] = []
    started = False
    for item in msg.content:
        if isinstance(item, TextContent):
            as_selection = _json_selection(item.text)
            if as_selection is not None:
                selection = as_selection
            else:
                text_parts.append(item.text)
        elif isinstance(item, MetadataContent):
            resp = extract_card_response(item)
            if resp and resp.selection:
                selection = dict(resp.selection)
            elif resp and resp.text:
                text_parts.append(resp.text)
        elif isinstance(item, ResourceContent):
            resources = item.resource if isinstance(item.resource, list) else [item.resource]
            ref = _image_ref(resources[0], item.resource_id)  # first resource is the primary one
            if ref:
                images.append(ref)
        elif isinstance(item, StartSessionContent):
            started = True
    return "\n".join(text_parts).strip(), selection, images, started


def attachments_enabled_message() -> ChatMessage:
    """Tells ASI:One this agent accepts uploads (enables the attach button)."""
    return ChatMessage(content=[MetadataContent(type="metadata", metadata=dict(ATTACHMENTS_METADATA))])


ATTACHMENTS_METADATA = {"attachments": "true"}


def build_reply(text: str, cards: list) -> ChatMessage:
    # Every reply re-announces upload support: ASI:One does not always send StartSessionContent
    # (e.g. when the agent is @mentioned), so a session-start-only announcement may never happen.
    content: list = [TextContent(type="text", text=text),
                     MetadataContent(type="metadata", metadata=dict(ATTACHMENTS_METADATA))]
    for card in cards:
        content.append(create_card_content(card, card_id=uuid4()))
    # No EndSessionContent: the card flow is a multi-turn conversation; ending the session after each reply
    # can stop ASI:One from delivering replies to later button clicks.
    return ChatMessage(content=content)


def create_agent(core: EventOSCore | None = None, *, local_endpoint: str | None = None,
                 seed: str | None = None, port: int | None = None) -> Agent:
    """Build the EventOS Planner agent.

    Default: Agentverse mailbox agent (what ASI:One uses). ``local_endpoint`` builds a plain
    local-endpoint agent instead, used by scripts/local_chat_test.py for offline protocol tests.
    """
    settings = get_settings()
    seed = seed or settings.agent_seed
    if not seed:
        sys.exit("AGENT_SEED is not set. Put a long random secret in .env (it determines the agent address).")

    core = core or EventOSCore.from_settings(settings)
    handler = MessageHandler(core, enable_cards=settings.enable_cards)

    network_kwargs = (
        {"endpoint": [local_endpoint], "publish_agent_details": False}
        if local_endpoint
        else {"mailbox": True, "publish_agent_details": True}
    )
    agent = Agent(
        name=AGENT_NAME,
        seed=seed,
        port=port or settings.agent_port,
        readme_path=str(PROJECT_ROOT / "AGENT_README.md"),
        description=DESCRIPTION,
        **network_kwargs,
    )
    protocol = Protocol(spec=chat_protocol_spec)

    @protocol.on_message(ChatMessage)
    async def handle_message(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(sender, ChatAcknowledgement(acknowledged_msg_id=msg.msg_id))
        ctx.logger.info("received content: " + ", ".join(
            f"{type(c).__name__}" + (f"(uri={c.resource.uri[:60] if not isinstance(c.resource, list) else 'list'})"
                                     if isinstance(c, ResourceContent) else "")
            for c in msg.content))
        text, selection, images, started = parse_incoming(msg)
        if started:
            await ctx.send(sender, attachments_enabled_message())
            if not (text or selection or images):
                return  # bare session start: nothing else to answer yet
        session = str(ctx.session) if getattr(ctx, "session", None) else None
        ctx.logger.info(f"chat from {sender[:16]}... session={session}: {text[:80]!r} selection={selection} "
                        f"images={len(images)}")
        reply = await handler.handle(sender, text, selection=selection, images=images, session=session)
        await ctx.send(sender, build_reply(reply.text, reply.cards))

    @protocol.on_message(ChatAcknowledgement)
    async def handle_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        pass

    agent.include(protocol, publish_manifest=True)

    @agent.on_event("startup")
    async def startup(ctx: Context):
        ctx.logger.info(f"EventOS Planner address: {agent.address}")
        ctx.logger.info(
            f"LLM: {'ASI1 (' + settings.asi1_model + ')' if settings.llm_enabled else 'none (deterministic fallback)'}; "
            f"vendors: {settings.vendor_source} (Google Places key {'set' if settings.places_enabled else 'missing'}); "
            f"cards: {settings.enable_cards}"
        )
        if settings.agentverse_api_key and not local_endpoint:
            await connect_mailbox(agent, settings.agentverse_api_key, ctx)

    return agent


async def connect_mailbox(agent: Agent, api_key: str, ctx: Context) -> None:
    """Programmatic equivalent of the Agent Inspector's 'Connect -> Mailbox' button.

    Uses the same SDK function the inspector's /connect handler calls. If Agentverse rejects
    the API key as a bearer token, fall back to connecting manually via the inspector link.
    """
    from uagents.mailbox import AgentverseConnectRequest, register_in_agentverse
    from uagents_core.registration import RegistrationRequest

    try:
        request = AgentverseConnectRequest(user_token=api_key, agent_type="mailbox")
        details = RegistrationRequest(
            address=agent.address,
            name=agent.name,
            handle=None,
            url=None,
            profile=agent._build_registration_profile().model_copy(update={"starter_prompts": STARTER_PROMPTS}),
            endpoints=agent._endpoints,
            protocols=list(agent.protocols.keys()),
            metadata=agent.metadata,
        )
        resp = await register_in_agentverse(
            request=request, identity=agent._identity, prefix=agent._prefix,
            agentverse=agent._agentverse, agent_details=details,
        )
    except Exception as exc:  # noqa: BLE001
        ctx.logger.warning(f"Automatic mailbox connection failed ({type(exc).__name__}: {exc}). "
                           "Use the inspector link above: Connect -> Mailbox.")
        return
    if resp.success:
        ctx.logger.info("Mailbox connected to Agentverse using AGENTVERSE_API_KEY.")
    else:
        ctx.logger.warning(f"Agentverse rejected automatic mailbox connection: {resp.detail}. "
                           "Use the inspector link above: Connect -> Mailbox.")


if __name__ == "__main__":
    create_agent().run()
