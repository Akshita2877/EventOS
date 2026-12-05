"""Chat message handling: session -> event_id, intent routing, reply rendering.

Network-free so it can be tested directly and driven by the demo script. Safety-relevant
intents (approve / reject / cancellation simulation) are routed deterministically and are
never decided by the LLM.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from eventos.agents.event_understanding import has_event_details, rule_based_extract
from eventos.config import DEMO_DIR
from eventos.core.execution import StepFailed, UserInputError
from eventos.core.orchestrator import EventOSCore
from eventos.integrations.llm_provider import LLMError
from eventos.integrations.vision_provider import ImageRef
from eventos.main_agent import formatters as F
from eventos.models.approval import ApprovalStatus
from eventos.models.event import EventBrief, EventStatus, WorkflowStage

log = logging.getLogger("eventos.handler")

CATEGORY_WORDS = {
    "venue": ["venue", "hall", "location"],
    "catering": ["cater", "food", "menu"],
    "photography": ["photo", "photographer"],
    "decor": ["decor", "florist", "flower", "floral"],
}
# Any natural request for visual inspiration opens the Inspiration Studio...
STUDIO_REQUEST = re.compile(
    r"inspiration|\binspo\b|mood ?board|pinterest|"
    r"\b(ideas?|looks?|themes?|aesthetics?)\b.*\b(wedding|party|event|decor|decoration|reception|birthday|"
    r"mandap|stage|table|flowers?|floral|venue|theme)|"
    r"\b(decor|decoration|floral|flower|theme|styling|centerpiece|stage|mandap|table)\s+(ideas?|inspo|looks?)|"
    r"\b(show|see|find|browse|get)\b.*\b(pictures?|photos?|images?|pics)\b.*\b(of|for)\b")
# ...except: a typed style description ("inspiration: ..."), the photo-link form, and sample mode.
# "I have no idea what I want" -> a diverse first round instead of a search.
NO_IDEA = re.compile(
    r"(no idea|don'?t know|do not know|not sure|unsure|undecided|haven'?t decided|no clue|clueless|"
    r"help me (figure|decide|choose|pick|find)|can'?t decide).{0,60}"
    r"(theme|decor|style|look|aesthetic|inspiration|want|vibe|colou?rs?)|"
    r"(theme|decor|style|look|aesthetic).{0,40}(no idea|don'?t know|not sure|undecided)")
NEW_JOURNEY = re.compile(r"\b(i'?m|i am|we'?re|we are)\s+(planning|organi[sz]ing|hosting|getting married)\b|"
                         r"\b(new event|start over)\b")
STYLE_CONFIRM = re.compile(
    r"^\s*(looks? (good|great|right|perfect)|that'?s (right|it|correct|perfect)|yes[,!.]?( (please|that'?s right|"
    r"find (the )?vendors))?|confirm( (the )?style)?|approve (the )?style|find vendors( for (this|it|my mood ?board))?|"
    r"perfect|correct|go ahead|start planning|confirm( and| &)? (start )?planning|plan it)\s*[.!]?\s*$")
STUDIO_EXCLUDE = re.compile(r"inspiration\s*:|add (an )?(inspiration )?(photo|picture|image)|"
                            r"upload (a )?(photo|picture|image)|sample inspiration|demo inspiration|https?://")
MENTION = re.compile(r"^\s*@agent1[0-9a-z]{20,}\s*", re.I)
URL_RE = re.compile(r"https?://\S+", re.I)
APPROVAL_ID = re.compile(r"\b([A-Fa-f0-9]{4})\b")
UPDATE_VERBS = re.compile(r"\b(change|update|make it|actually|set|now|increase|decrease|instead|move|reduce|lower|"
                          r"raise|bump|cut)\b", re.I)

INTENTS = ["create_or_update_event", "inspiration", "discover", "compatibility", "budget", "quotes",
           "negotiate", "book", "tasks", "cancellation", "status", "plan", "help"]
INTENT_SYSTEM = (
    "Classify the user's message for an event-planning assistant into exactly one intent: "
    + ", ".join(INTENTS) + '. Respond as JSON: {"intent": "<intent>", "category": "<venue|catering|'
    'photography|decor|null>"}'
)


@dataclass
class Reply:
    text: str
    cards: list[Any] = field(default_factory=list)
    event_id: str | None = None
    suggestions: list[str] = field(default_factory=list)  # rendered as clickable buttons


# Suggested next prompts per intent (shown as "Next steps" buttons when cards are on).
NEXT_STEPS: dict[str, list[str]] = {
    "brief_complete": ["plan everything", "find inspiration", "find vendors demo"],
    "plan": ["load sample quotes", "compare catering quotes", "simulate caterer cancellation"],
    "sample_inspiration": ["find vendors", "plan everything"],
    "inspiration": ["find vendors", "plan everything"],
    "discover": ["check compatibility", "budget"],
    "compatibility": ["budget", "load sample quotes"],
    "budget": ["load sample quotes", "compare catering quotes", "negotiate catering"],
    "load_quotes": ["compare catering quotes", "budget"],
    "add_quote": ["compare catering quotes", "budget"],
    "quotes": ["negotiate catering", "book catering", "budget"],
    "select": ["check compatibility", "budget"],
    "tasks": ["simulate caterer cancellation", "status"],
    "task_done": ["show tasks", "status"],
    "decision": ["show tasks", "budget", "status"],
    "status": ["plan everything", "show tasks", "history"],
    "history": ["status"],
    "help": ["use sample event", "plan everything", "status"],
}


def find_category(text: str, default: str | None = None) -> str | None:
    low = text.lower()
    for cat, words in CATEGORY_WORDS.items():
        if any(w in low for w in words):
            return cat
    return default


def _source_override(low: str) -> str | None:
    if re.search(r"\blive\b|\breal\b|google", low):
        return "google"
    if re.search(r"\bdemo\b|\bsample\b", low):
        return "demo"
    return None


class MessageHandler:
    def __init__(self, core: EventOSCore, enable_cards: bool = False):
        self.core = core
        self.enable_cards = enable_cards

    # ------------------------------------------------------------ entry point
    async def handle(self, sender: str, text: str, selection: dict | None = None,
                     images: list[ImageRef] | None = None, session: str | None = None) -> Reply:
        # ASI:One prefixes "@agent1q..." when the agent is mentioned in a general chat.
        text = MENTION.sub("", (text or "")).strip()
        images = list(images or [])
        if not re.search(r"\bquote from\b", text, re.I):
            links = URL_RE.findall(text)
            if links:  # pasted inspiration links: direct images or pages with a preview image
                images += [ImageRef(u.rstrip(").,")) for u in links]
                text = URL_RE.sub("", text).strip()
        repo = self.core.repo
        chat_key = f"{sender}#{session}" if session else None
        event_id = repo.get_session_event(chat_key) if chat_key else None
        if event_id is None:
            latest = repo.get_session_event(sender)
            # A new ASI:One chat that starts planning gets a fresh event; anything else continues.
            event_id = None if (chat_key and latest and NEW_JOURNEY.search(text.lower())) else latest
            if event_id is None and latest:
                repo.set_session_event(sender, None)
        if event_id and not repo.event_exists(event_id):
            event_id = None
        try:
            reply = await self._route(sender, text, event_id, selection or {}, images or [])
        except UserInputError as exc:
            reply = Reply(f"{exc}")
        except StepFailed as exc:
            log.error("step failed: %s", exc)
            reply = Reply(f"Sorry - the **{exc.module}** step failed ({exc.error}). Nothing was changed "
                          f"for that step; you can retry.")
        except Exception as exc:  # last-resort guard: never crash the agent
            log.exception("unhandled error")
            reply = Reply(f"Sorry, something went wrong ({type(exc).__name__}). Nothing was committed.")
        if self.enable_cards:
            if reply.suggestions:
                reply.cards.append(F.next_steps_card(reply.suggestions))
        else:
            reply.cards = []
        reply.event_id = reply.event_id or repo.get_session_event(sender)
        if reply.event_id:
            repo.set_session_event(sender, reply.event_id)
            if chat_key:
                repo.set_session_event(chat_key, reply.event_id)
        return reply

    # --------------------------------------------------------------- routing
    async def _route(self, sender: str, text: str, event_id: str | None, selection: dict,
                     images: list[ImageRef]) -> Reply:
        low = text.lower()
        action = selection.get("action")

        if action:
            return await self._card_action(sender, event_id, selection)
        if not text and not images:
            return Reply(F.HELP_TEXT)
        if re.fullmatch(r"(help|\?|what can you do\??|menu|commands)", low):
            return Reply(F.HELP_TEXT)
        if re.search(r"\b(new event|start over|reset)\b", low):
            self.core.repo.set_session_event(sender, None)
            return Reply("Started fresh. Describe your next event.\n\n" + F.HELP_TEXT)
        if re.search(r"\b(use|load) (the )?(sample|demo) event\b", low):
            return self._sample_event(sender)

        if event_id and not images:
            staged = await self._stage_route(sender, event_id, text, low)
            if staged is not None:
                return staged
        studio = None if images else self._studio_command(low)  # attached photos take priority
        if studio is not None:
            return await self._studio(sender, event_id, studio[0], text, **studio[1])

        if images:
            return await self._inspiration_images(sender, text, event_id, images)

        if event_id is None:
            if has_event_details(text):
                return await self._understand(sender, text, None)
            return Reply("Welcome to EventOS! " + F.HELP_TEXT, [F.event_form_card()],
                         suggestions=NEXT_STEPS["help"][:1])

        brief = self.core.repo.get_event(event_id)

        # -- safety-relevant, deterministic intents first
        if re.search(r"\b(approve|approved|reject|decline)\b", low):
            return await self._decide(event_id, low)
        if "cancel" in low and re.search(r"\b(simulat|demo|test|what if|pretend)", low):
            cat = find_category(low, "catering")
            plan, approval = await self.core.simulate_cancellation(event_id, cat)
            cards = [F.approval_card(approval)] if approval else []
            return Reply(F.contingency_text(plan, approval), cards)

        # -- event details / updates
        if brief.status == EventStatus.NEEDS_INFO and has_event_details(text):
            return await self._understand(sender, text, event_id)
        if not re.search(r"\bquote from\b", low):
            found = rule_based_extract(text)
            essentials = {"event_type", "location", "date", "guest_count", "budget"} & set(found)
            if found and (UPDATE_VERBS.search(low) or len(essentials) >= 2):
                return await self._understand(sender, text, event_id)

        intent, cat = self._keyword_intent(low)
        if intent is None:
            if has_event_details(text):
                return await self._understand(sender, text, event_id)
            intent, cat = self._llm_intent(text)
        return await self._dispatch(sender, event_id, intent, cat, text, low)

    def _keyword_intent(self, low: str) -> tuple[str | None, str | None]:
        cat = find_category(low)
        checks = [
            (r"\bdone\b|\bcomplete[d]?\b|\bfinished\b", "task_done"),
            (r"sample quote|load quote|demo quote", "load_quotes"),
            (r"\bquote from\b", "add_quote"),
            (r"\bcompare\b|\bquot", "quotes"),
            (r"negotiat|counter.?offer|discount|lower the price", "negotiate"),
            (r"\bbook\b|\breserve\b", "book"),
            (r"\b(select|choose|switch to|pick|go with)\b", "select"),
            (r"\btask|timeline|checklist|to-?do|deadline", "tasks"),
            (r"\bhistory\b|\blog\b|\bruns\b", "history"),
            (r"plan (it|everything|all|my event)|full plan|end.to.end|run the plan|plan the (wedding|event)", "plan"),
            (r"compatib|work together|conflict|enquir|inquir|verify", "compatibility"),
            (r"\bbudget\b|\bcost|\bspend|afford|how much", "budget"),
            (r"sample inspiration|demo inspiration", "sample_inspiration"),
            (r"add (an )?(inspiration )?(photo|picture|image)|upload (a )?(photo|picture|image)", "add_photo"),
            (r"inspiration|\bstyle\b|\blook\b|\bvibe|aesthetic|mood ?board|pinterest", "inspiration"),
            (r"\bfind\b|discover|\bsearch|vendors?\b|venues|caterers|photographers|florists|shortlist", "discover"),
            (r"\bstatus\b|summary|where are we|overview|\bbrief\b", "status"),
        ]
        for pat, intent in checks:
            if re.search(pat, low):
                return intent, cat
        return None, cat

    def _llm_intent(self, text: str) -> tuple[str, str | None]:
        if not self.core.llm.available:
            return "help", None
        try:
            data = self.core.llm.complete_json(INTENT_SYSTEM, text, max_tokens=60)
        except LLMError:
            return "help", None
        intent = data.get("intent") if data.get("intent") in INTENTS else "help"
        cat = data.get("category") if data.get("category") in CATEGORY_WORDS else None
        # Never let the LLM trigger cancellations or approvals.
        if intent in ("cancellation", "book"):
            intent = "help"
        return intent, cat

    async def _dispatch(self, sender, event_id, intent, cat, text, low) -> Reply:
        reply = await self._dispatch_intent(sender, event_id, intent, cat, text, low)
        # Approval replies already carry Approve / Reject buttons.
        if not reply.suggestions and intent not in ("negotiate", "book"):
            reply.suggestions = list(NEXT_STEPS.get(intent, []))
        return reply

    async def _dispatch_intent(self, sender, event_id, intent, cat, text, low) -> Reply:
        c = self.core
        if intent == "create_or_update_event":
            return await self._understand(sender, text, event_id)
        if intent == "plan":
            p = await c.plan(event_id, _source_override(low))
            compact = self.enable_cards
            body = "\n\n---\n\n".join([
                F.discovery_text(p.discovery, compact=compact), F.compatibility_text(p.compatibility),
                F.budget_text(p.budget), F.tasks_summary(p.tasks) if compact else F.tasks_text(p.tasks)])
            head = ("# Full plan\n_EventOS Core ran: vendor discovery (4 categories in parallel) -> compatibility -> "
                    "budget + task coordination (in parallel), all on the shared event record._")
            return Reply(head + "\n\n" + body, F.vendor_carousels(p.discovery))
        if intent == "add_photo":
            return Reply("Paste a link to an inspiration photo (an image link, or a page like a Pinterest pin), "
                         "or describe the look in words.", [F.inspiration_form_card()])
        if intent == "sample_inspiration":
            return Reply(F.inspiration_text(await c.analyze_inspiration(event_id, sample=True)))
        if intent == "inspiration":
            desc = re.sub(r"^\s*(inspiration|style|my style|the look)\s*[:\-]\s*", "", text, flags=re.I)
            return Reply(F.inspiration_text(await c.analyze_inspiration(event_id, text=desc)))
        if intent == "discover":
            cats = (cat,) if cat and re.search(r"only|just", low) else None
            o = await c.discover_vendors(event_id, _source_override(low), cats or ("venue", "catering", "photography", "decor"))
            return Reply(F.discovery_text(o, compact=self.enable_cards), F.vendor_carousels(o))
        if intent == "compatibility":
            return Reply(F.compatibility_text(await c.evaluate_compatibility(event_id)))
        if intent == "budget":
            b = await c.budget_report(event_id)
            return Reply(F.budget_text(b), [F.budget_card(b)])
        if intent == "load_quotes":
            return Reply(F.quotes_loaded_text(await c.load_sample_quotes(event_id)))
        if intent == "add_quote":
            m = re.search(r"quote from\s+(.+?)\s*:\s*(.+)", text, re.I | re.S)
            if not m:
                raise UserInputError("Use the format: `quote from <vendor name>: <quote text>`")
            return Reply(F.quote_added_text(await c.add_quote_text(event_id, m.group(1), m.group(2))))
        if intent == "quotes":
            if cat:
                return Reply(F.comparison_text(await c.compare_quotes(event_id, cat)))
            parts = []
            for category in ("venue", "catering", "photography", "decor"):
                try:
                    parts.append(F.comparison_text(await c.compare_quotes(event_id, category)))
                except UserInputError:
                    continue
            if not parts:
                raise UserInputError("No quotes on file. Say `load sample quotes` (demo) or "
                                     "`quote from <vendor>: <text>`.")
            return Reply("\n\n---\n\n".join(parts))
        if intent == "negotiate":
            o = await c.negotiate(event_id, cat or "catering")
            return Reply(F.negotiation_text(o), [F.approval_card(o.approval)])
        if intent == "book":
            if not cat:
                raise UserInputError("Which category should I request a booking for? e.g. `book venue`.")
            r = await c.request_booking(event_id, cat)
            return Reply(F.approval_text(r.approval), [F.approval_card(r.approval)])
        if intent == "select":
            ref = re.sub(r".*?\b(select|choose|switch to|pick|go with)\b\s*", "", text, flags=re.I).strip(" .")
            v = await c.select_vendor(event_id, ref)
            return Reply(f"Selected **{v.name}** for {v.category.value} [{v.provenance_label()}]. "
                         f"This is a planning selection, not a booking.\n\nNext: `check compatibility` or `budget`")
        if intent == "tasks":
            return Reply(F.tasks_text(await c.tasks(event_id)))
        if intent == "task_done":
            m = re.search(r"\b(?:done|complete[d]?|finished)\s+([a-z_]+)", low)
            if not m:
                raise UserInputError("Use `done <task key>`, e.g. `done confirm_guest_count`.")
            t = await c.complete_task(event_id, m.group(1))
            return Reply(f"Marked **{t.title}** as done.\n\n" + F.tasks_text(await c.tasks(event_id)))
        if intent == "history":
            return Reply(F.history_text(c.history(event_id)))
        if intent == "status":
            return Reply(F.status_text(await c.status(event_id)))
        return Reply(F.HELP_TEXT)

    # ------------------------------------------------------ workflow stages
    def _theme(self, event_id: str) -> str | None:
        board = self.core.repo.get_mood_board(event_id)
        return board.style_profile.theme if board.style_profile else None

    def _requirements_or_brief(self, event_id: str, brief: EventBrief, problems: list[str] | None = None) -> Reply:
        """After the style is confirmed: ask only for missing details, else go to brief confirmation.

        ``problems`` is None right after style confirmation, a list after a requirements submission.
        """
        wf = self.core.workflow
        if wf.missing_requirements(brief):
            wf.set_stage(event_id, WorkflowStage.EVENT_REQUIREMENTS)
            text = F.requirements_intro(brief)
            if problems:
                text += "\n" + "\n".join(f"_Couldn't use {p}_" for p in problems)
            return Reply(text, [F.requirements_form(brief)], event_id)
        wf.set_stage(event_id, WorkflowStage.EVENT_BRIEF_CONFIRMATION)
        brief = self.core.repo.get_event(event_id)
        theme = self._theme(event_id)
        intro = ("## Your inspiration board is ready!\nI already have your key event details; add more with the "
                 "card (venue type, ZIP, photo/video...) or confirm the brief.\n\n" if problems is None else "")
        return Reply(intro + F.brief_summary_text(brief, theme, problems or []),
                     [F.brief_confirm_card(brief, theme), F.requirements_form(brief)], event_id)

    @staticmethod
    def _details_from_text(text: str) -> dict:
        found = rule_based_extract(text)
        values: dict = {}
        if found.get("event_type"):
            values["event_type"] = found["event_type"].value
        if found.get("date"):
            values["date"] = found["date"].isoformat()
        if found.get("location"):
            values["location"] = found["location"]
        if found.get("guest_count"):
            values["guests"] = found["guest_count"]
        if found.get("budget"):
            values["budget"] = str(found["budget"])
        if m := re.search(r"\b(\d{5})(?:-\d{4})?\b", text):
            if not found.get("budget") or m.group(1) not in str(found["budget"]):
                values["zip_code"] = m.group(1)
        low = text.lower()
        if "video" in low:
            values["photo_video"] = "photography + videography"
        if found.get("dietary_requirements"):
            values["dietary"] = ", ".join(found["dietary_requirements"])
        if found.get("accessibility_requirements"):
            values["accessibility"] = ", ".join(found["accessibility_requirements"])
        for word in ("indoor", "outdoor"):
            if re.search(rf"\b{word}\b", low):
                values["indoor_outdoor"] = word
        return values

    async def _submit_requirements(self, event_id: str, values: dict) -> Reply:
        brief, problems = await self.core.workflow.submit_requirements(event_id, values)
        return self._requirements_or_brief(event_id, brief, problems)

    async def _full_plan(self, event_id: str) -> Reply:
        plan = await self.core.workflow.confirm_brief(event_id)
        text = F.full_plan_text(plan)
        if not plan.cached_text:
            self.core.workflow.remember_plan(event_id, text)
        return Reply(text, F.full_plan_cards(plan), event_id,
                     suggestions=["find cheaper decorators", "find more venues", "show tasks"])

    async def _stage_route(self, sender: str, event_id: str, text: str, low: str) -> Reply | None:
        """Routing that depends on where the user is in the inspiration-first journey."""
        c = self.core
        brief = c.repo.get_event(event_id)
        stage = brief.workflow_stage
        board = c.repo.get_mood_board(event_id)
        if STYLE_CONFIRM.match(low) and board.style_profile and not board.style_profile.confirmed:
            return await self._studio(sender, event_id, "confirm", text)
        if stage == WorkflowStage.EVENT_REQUIREMENTS:
            values = self._details_from_text(text)
            if values:
                return await self._submit_requirements(event_id, values)
        if stage == WorkflowStage.EVENT_BRIEF_CONFIRMATION:
            if STYLE_CONFIRM.match(low):
                return await self._full_plan(event_id)
            if re.search(r"\bedit( the)? (details|brief)\b|\bchange (details|brief)\b", low):
                return Reply("What should I change?", [F.requirements_form(brief)], event_id)
            values = self._details_from_text(text)
            if values:
                return await self._submit_requirements(event_id, values)
        if stage in (WorkflowStage.FINAL_PLAN, WorkflowStage.PLAN_MODIFICATION):
            wf = c.workflow
            from eventos.core.planning_workflow import category_from_text
            if re.search(r"\bcheaper\b|\bless expensive\b|\blower[- ]cost\b|\bbudget[- ]friendly\b", low):
                cat = category_from_text(low)
                if cat:
                    return Reply(F.cheaper_text(cat, await wf.cheaper(event_id, cat)), event_id=event_id,
                                 suggestions=["budget", "status"])
            if re.search(r"\b(more|other|additional|different) venues?\b", low):
                alt, out = await wf.more_venues(event_id)
                return Reply(f"_Searched again with focus: {alt}._\n\n" + F.discovery_text(out, compact=self.enable_cards),
                             F.vendor_carousels(out), event_id)
            if m := re.search(r"\b(different|another|other|new)\s+(\w+)", low):
                cat = category_from_text(m.group(2))
                if cat and cat != "venue":
                    v = await wf.different_vendor(event_id, cat)
                    compat, budget, _ = await wf.refresh_after_brief_change(event_id, [])
                    return Reply(f"Switched {cat} to **{v.name}** [{v.provenance_label()}].\n\n"
                                 + F.compatibility_text(compat) + "\n\n" + F.combined_budget_text(budget), event_id=event_id)
            if m := re.search(r"colou?r(?:s| palette)?\s+(?:to|into)\s+(.+)", low):
                plan = await wf.refresh_design(event_id, {"colors": m.group(1).strip(" .")})
                return Reply("Palette updated; vendor style matches, design checks and inquiry drafts refreshed.\n\n"
                             + F.design_plan_text(plan, c.repo.get_event(event_id)), F.design_plan_cards(plan), event_id)
            if has_event_details(text) and (UPDATE_VERBS.search(low) or re.search(r"\b(reduce|lower|raise|bump|cut)\b", low)):
                result = await c.understand(text, event_id)
                fields = [f for f in result.updated_fields if f in ("guest_count", "budget", "date", "location")]
                if fields:
                    compat, budget, tasks = await wf.refresh_after_brief_change(event_id, fields)
                    out = [f"Updated {', '.join(f.replace('_', ' ') for f in fields)}. Re-ran the budget (all services) "
                           f"and venue/vendor checks; vendor shortlists are unchanged."]
                    out += [F.combined_budget_text(budget) if hasattr(budget, "lines") and hasattr(budget, "reserves")
                            else F.budget_text(budget), F.compatibility_text(compat)]
                    if tasks:
                        out.append(F.tasks_summary(tasks))
                    return Reply("\n\n".join(out), event_id=event_id)
        return None

    # --------------------------------------------------- inspiration studio
    @staticmethod
    def _studio_command(low: str) -> tuple[str, dict] | None:
        """Text commands for the Studio (cards send studio_* actions instead)."""
        if re.search(r"\b(finish|analy[sz]e|done with|submit)\b.*\bmood ?board\b", low):
            return "finish", {}
        if re.search(r"\b(view|show|see|open|review)\b.*\bmood ?board\b|^mood ?board$", low):
            return "board", {}
        if NO_IDEA.search(low):
            return "explore", {}
        if re.fullmatch(r"\s*(continue|continue (browsing|exploring|discovering|searching)|keep (going|browsing|"
                        r"exploring)|show (me )?more|more|more (photos|images|pictures|ideas|options|inspiration)|"
                        r"next( batch| page| round)?|load more|see more)\s*(please)?\s*[.!]?\s*", low):
            return "continue", {}
        if re.fullmatch(r"\s*undo\s*", low):
            return "round", {"offset": -1}
        if m := re.match(r"\s*refine\b\s*(?:(\w+)\s*)?:\s*(.+)", low):
            field_name, value = m.group(1), m.group(2)
            return "refine", {"changes": {field_name: value} if field_name else {"notes": value}}
        if STUDIO_REQUEST.search(low) and not STUDIO_EXCLUDE.search(low):
            return "search", {}
        if m := re.fullmatch(r"\s*(?:add|save|keep)\s+(?:image\s+)?#?(\d)\s*", low):
            return "add", {"index": int(m.group(1))}
        if m := re.fullmatch(r"\s*remove\s+(?:image\s+)?#?(\d)\s*", low):
            return "remove", {"board_index": int(m.group(1))}
        if m := re.fullmatch(r"\s*(?:open|view|show)\s+(?:image\s+)?#?(\d)\s*", low):
            return "view", {"index": int(m.group(1))}
        if m := re.fullmatch(r"\s*more\s+like\s+(?:this|that|image\s+)?#?(\d)?\s*", low):
            return "more", {"index": int(m.group(1)) if m.group(1) else None}
        if m := re.fullmatch(r"\s*different(?:\s+direction)?\s*#?(\d)?\s*", low):
            return "direction", {"index": int(m.group(1)) if m.group(1) else None}
        if re.fullmatch(r"\s*(back|previous( round)?|go back)\s*", low):
            return "round", {"offset": -1}
        if m := re.fullmatch(r"\s*round\s+(\d+)\s*", low):
            return "round", {"round_no": int(m.group(1))}
        return None

    async def _studio(self, sender: str, event_id: str | None, kind: str, text: str, **kw) -> Reply:
        c = self.core
        if event_id is None:  # the Studio can be the very first thing a user does
            if has_event_details(text):
                event_id = (await self._understand(sender, text, None)).event_id
            else:
                brief = c.repo.save_event(EventBrief())
                c.repo.set_session_event(sender, brief.event_id)
                event_id = brief.event_id
        board = c.repo.get_mood_board(event_id)
        # Resolve "image 2" (current round) / "remove 2" (board) / "more like this" (current focus).
        if "index" in kw or "board_index" in kw:
            idx = kw.pop("index", None)
            bidx = kw.pop("board_index", None)
            if bidx is not None:
                if not 1 <= bidx <= len(board.selected_images):
                    raise UserInputError(f"Your mood board has {len(board.selected_images)} images.")
                kw["image"] = board.selected_images[bidx - 1].key
            elif idx is not None:
                rnd = c.repo.get_round(event_id, board.current_round_no) if board.current_round_no else None
                if rnd is None:
                    raise UserInputError("No results yet. Say `find inspiration <your style>` to start.")
                if not 1 <= idx <= len(rnd.results):
                    raise UserInputError(f"Pick a number from 1 to {len(rnd.results)}.")
                kw["image"] = rnd.results[idx - 1].key
            elif kind in ("more", "direction"):
                kw["image"] = board.current_reference_key or (board.selected_images[-1].key if board.selected_images else None)
                if not kw["image"]:
                    raise UserInputError("Which image? Say e.g. `more like 2`, or tap Open on an image first.")
        if kind == "finish":
            result = await c.finish_mood_board(event_id)
            brief = c.repo.get_event(event_id)
            return Reply(F.studio_finish_text(result, brief), [F.style_confirm_card(result.profile)], event_id)
        if kind == "refine":
            result = await c.refine_style(event_id, kw.get("changes", {}))
            brief = c.repo.get_event(event_id)
            return Reply(F.studio_finish_text(result, brief), [F.style_confirm_card(result.profile)], event_id)
        if kind == "confirm":
            brief = await c.confirm_style(event_id)
            return self._requirements_or_brief(event_id, brief)
        if kind == "execute":
            plan = await c.execute_design(event_id)
            return Reply(F.design_plan_text(plan, c.repo.get_event(event_id)), F.design_plan_cards(plan), event_id)
        if kind == "search":
            result = await c.studio_action(event_id, "search", text=text)
        else:
            result = await c.studio_action(event_id, kind, **kw)
        compact = self.enable_cards
        if result.focus is not None:  # detail view (open / add)
            if kind == "view":
                c.repo.save_mood_board(result.board.model_copy(update={"current_reference_key": result.focus.key}))
            return Reply(F.studio_detail_text(result), [F.studio_detail_card(result),
                                                        F.studio_controls_card(result.board, result.board.current_round_no)],
                         event_id)
        if result.round is not None:
            return Reply(F.studio_round_text(result, compact), F.studio_round_cards(result), event_id)
        return Reply(F.studio_board_text(result, compact), F.studio_board_cards(result), event_id)

    # --------------------------------------------------------------- helpers
    async def _inspiration_images(self, sender: str, text: str, event_id: str | None,
                                  images: list[ImageRef]) -> Reply:
        """Photos can arrive at any stage, including the very first message."""
        prefix = ""
        if event_id is None or has_event_details(text):
            if has_event_details(text):  # e.g. photo + "garden wedding in San Jose for 150 guests"
                understood = await self._understand(sender, text, event_id)
                event_id = understood.event_id
            else:  # photo first: start a draft event and ask for details afterwards
                brief = self.core.repo.save_event(EventBrief())
                self.core.repo.set_session_event(sender, brief.event_id)
                event_id = brief.event_id
                prefix = "Started a new event from your inspiration photos.\n\n"
        r = await self.core.analyze_inspiration(event_id, text=text, images=images)
        brief = self.core.repo.get_event(event_id)
        out = prefix + F.inspiration_text(r, brief)
        if brief.missing_fields():
            return Reply(out, [F.event_form_card(brief)], event_id)
        return Reply(out, event_id=event_id, suggestions=["find vendors", "plan everything"])

    async def _understand(self, sender: str, text: str, event_id: str | None) -> Reply:
        r = await self.core.understand(text, event_id)
        self.core.repo.set_session_event(sender, r.brief.event_id)
        cards = [F.brief_card(r.brief)] if not r.missing_fields else [F.event_form_card(r.brief)]
        return Reply(F.understanding_text(r, is_new=event_id is None), cards, r.brief.event_id,
                     suggestions=[] if r.missing_fields else NEXT_STEPS["brief_complete"])

    def _sample_event(self, sender: str) -> Reply:
        with open(DEMO_DIR / "sample_event.json", encoding="utf-8") as f:
            data = json.load(f)
        data.pop("_notice", None)
        brief = self.core.create_event_from_dict(data)
        self.core.repo.set_session_event(sender, brief.event_id)
        return Reply("## Sample event loaded (demo)\n" + F.brief_text(brief) + "\n\nNext: `plan everything`",
                     [F.brief_card(brief)], brief.event_id, suggestions=NEXT_STEPS["brief_complete"])

    async def _decide(self, event_id: str, low: str) -> Reply:
        approve = bool(re.search(r"\b(approve|approved)\b", low))
        m = APPROVAL_ID.search(low)
        pending = self.core.repo.list_approvals(event_id, ApprovalStatus.PENDING)
        if m:
            approval_id = m.group(1).upper()
        elif len(pending) == 1:
            approval_id = pending[0].approval_id
        elif not pending:
            raise UserInputError("There are no pending approvals.")
        else:
            raise UserInputError("Several approvals are pending - please include the id:\n"
                                 + "\n".join(f"- `{a.approval_id}` {a.summary}" for a in pending))
        d = await self.core.decide(event_id, approval_id, approve)
        return Reply(F.decision_text(d), suggestions=NEXT_STEPS["decision"])

    async def _card_action(self, sender: str, event_id: str | None, sel: dict) -> Reply:
        action = sel.get("action")
        if action == "requirements_submit" and event_id:
            values = {k: v for k, v in sel.items() if k not in ("action", "approved") and v not in (None, "")}
            return await self._submit_requirements(event_id, values)
        if action == "brief_confirm" and event_id:
            return await self._full_plan(event_id)
        if action == "brief_edit" and event_id:
            return Reply("What should I change?", [F.requirements_form(self.core.repo.get_event(event_id))], event_id)
        if isinstance(action, str) and action.startswith("studio_"):
            kind = action.removeprefix("studio_")
            if kind == "new":
                return Reply("What look are you after? e.g. `find inspiration elegant indian garden wedding`",
                             [F.studio_search_form()], event_id)
            if kind == "search":
                return await self._studio(sender, event_id, "search", str(sel.get("query") or ""))
            if kind == "refine":
                return Reply("What should I change?", [F.style_refine_form()], event_id)
            if kind == "refine_submit":
                changes = {k: str(v) for k, v in sel.items() if k in ("theme", "colors", "flowers", "decor", "notes") and v}
                return await self._studio(sender, event_id, "refine", "", changes=changes)
            kw = {}
            if sel.get("image"):
                kw["image"] = str(sel["image"])
            if sel.get("round_no") is not None:
                kw["round_no"] = int(sel["round_no"])
            return await self._studio(sender, event_id, kind, "", **kw)
        if action == "say" and sel.get("text"):
            # A "Next steps" button: behave exactly as if the user typed the prompt.
            return await self._route(sender, str(sel["text"]), event_id, {}, [])
        if action == "add_inspiration":
            if sel.get("image_url"):
                return await self._route(sender, f"{sel.get('note') or ''} {sel['image_url']}".strip(),
                                         event_id, {}, [])
            return Reply("Paste a link to an inspiration photo (an image link, or a page like a Pinterest pin), "
                         "or describe the look in words.", [F.inspiration_form_card()], event_id)
        if action == "create_event":
            return await self._route(sender, F.form_to_text(sel), event_id, {}, [])
        if event_id is None:
            return Reply("No active event. Describe your event first.")
        if action == "select" and sel.get("vendor_id"):
            v = await self.core.select_vendor(event_id, str(sel["vendor_id"]))
            return Reply(f"Selected **{v.name}** for {v.category.value} [{v.provenance_label()}]. "
                         f"This is a planning selection, not a booking.",
                         suggestions=NEXT_STEPS["select"])
        if action in ("approve", "reject") and sel.get("approval_id"):
            d = await self.core.decide(event_id, str(sel["approval_id"]), action == "approve")
            return Reply(F.decision_text(d), suggestions=NEXT_STEPS["decision"])
        mapping = {"plan": "plan", "compatibility": "compatibility", "budget": "budget",
                   "negotiate": "negotiate", "discover": "discover"}
        if action in mapping:
            return await self._dispatch(sender, event_id, mapping[action], sel.get("category"), "", "")
        return Reply(F.HELP_TEXT)
