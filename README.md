# EventOS: the autonomous operating system for events

**Every event. One intelligent system.** Built for the SJSU Fetch-a-thon 2026 (ASI:One Agent Challenge).

EventOS turns a sentence like *"a romantic garden wedding in San Jose for 150 guests with a budget of $35,000"* into a coordinated plan:

- an event brief
- a vendor shortlist
- compatibility checks between the chosen vendors
- a reproducible budget
- quotation comparisons
- negotiation drafts
- a task graph
- recovery from vendor cancellations

You use it entirely through **ASI:One chat**. A Fetch.ai uAgent speaks the Agent Chat Protocol and is registered on Agentverse.

It is wedding-first, but the event model, task templates and budget allocations are keyed by event type, so other event types can be added.

---

## Contents
1. [Architecture](#architecture)
2. [ASI:One vs EventOS: who does what](#asione-vs-eventos-who-does-what)
3. [Specialized modules](#specialized-modules)
4. [Shared event memory](#shared-event-memory)
5. [Setup (macOS)](#setup-macos)
6. [Run](#run)
7. [Agentverse registration and ASI:One testing](#agentverse-registration-and-asione-testing)
8. [Demo walkthrough](#demo-walkthrough)
9. [Credentials checklist](#credentials-checklist)
10. [Data honesty rules](#data-honesty-rules)
11. [Tests](#tests)
12. [Project layout](#project-layout)
13. [GitHub publishing checklist](#github-publishing-checklist)
14. [Known limitations and future work](#known-limitations-and-future-work)

---

## Architecture

```mermaid
flowchart TD
    U[User in ASI:One chat] -->|Agent Chat Protocol 0.3.0 via Agentverse mailbox| A
    subgraph EventOS Planner uAgent
      A[main_agent/agent.py<br/>ChatMessage / ChatAcknowledgement] --> H[message_handler.py<br/>session -> event_id, deterministic routing]
    end
    H --> C[EventOS Core - core/orchestrator.py<br/>dependencies, concurrency, approvals, retries, run log]
    C --> EU[Event Understanding]
    C --> IN[Inspiration]
    C --> VD[Vendor Discovery]
    C --> CO[Compatibility Engine]
    C --> BU[Budget]
    C --> QU[Quotation Intelligence]
    C --> NE[Negotiation]
    C --> TA[Coordination]
    C --> CT[Contingency]
    CT -.reuses.-> CO & BU & TA
    EU & IN & VD & CO & BU & QU & NE & TA & CT --> DB[(Shared event memory<br/>SQLite via SQLAlchemy, keyed by event_id)]
    VD --> GP[Google Places API New] & DM[Demo dataset]
    EU & IN & QU --> LLM[ASI:One LLM asi1<br/>OpenAI-compatible]
    NE --> EM[Email provider<br/>simulated]
```

More detail: [docs/architecture.md](docs/architecture.md).

## ASI:One vs EventOS: who does what

| Layer | Responsibility |
|---|---|
| **ASI:One** (Fetch.ai) | The user-facing chat. It finds agents registered on Agentverse (keyword plus semantic matching on the agent's name, description and README), forwards the user's messages to the chosen agent as `ChatMessage`s, and shows the replies. Planner Mode can split a complex request across several Agentverse agents and combine their answers. |
| **EventOS Planner Agent** (`eventos/main_agent`) | The single agent registered on Agentverse. It acknowledges every message, maps the sender to their event, routes the request, and replies with Markdown (plus optional Interactive Cards). |
| **EventOS Core** (`eventos/core`) | Our own application-specific orchestrator. ASI:One does not know about our internal modules, so the Core owns: step order, auto-running missing prerequisites, running independent work in parallel, approval gates, retries and timeouts, run logging, and persistence. |
| **Specialized modules** (`eventos/agents`) | Python services, deterministic wherever possible, that all read and write the same event record. They are deliberately **not** separate Agentverse agents: they share state and run in one transaction scope, and separate agents would only add network hops. |

**What we verified about Planner Mode.** The Innovation Lab pages we read (docs v1.0.5) do not document Planner Mode's delegation behaviour, so we make no claims about it. EventOS does not depend on it. A direct chat with the EventOS Planner in ASI:One runs the whole workflow, because the orchestration happens inside EventOS. If Planner Mode routes a sub-task to EventOS, that arrives as an ordinary `ChatMessage` and is handled the same way.

## Specialized modules

| Module | File | What it does | LLM? |
|---|---|---|---|
| A. Event Understanding | `agents/event_understanding.py` | Extracts the brief, validates each field (Pydantic), rejects past dates and invalid values, asks only for missing essentials (type, location, date, guests, budget), and merges follow-ups into the stored brief. | Optional, with a regex parser as fallback |
| B. Inspiration | `agents/inspiration.py` | Builds one style profile (colors, flowers, decor, venue aesthetic, mood) from up to 4 photos (ASI:One vision), text, or a labeled SAMPLE profile. Photos work at any stage, including before the event exists (a draft event is started). Fills the brief's colors and theme when unset, and produces per-category keywords for vendor ranking. | Vision for photos |
| C. Vendor Discovery | `agents/vendor_discovery.py` | Searches the 4 categories in parallel (Google Places Text Search or demo data), filters by capacity and business status, and ranks with a transparent score (rating, reviews, theme match, price fit, data completeness). | No |
| D. Compatibility Engine | `agents/compatibility.py` | 12 rule families: venue selected, venue capacity, accessibility, curfew, external catering (with external-vendor fees), kitchen, setup access, delivery windows, insurance, caterer capacity, dietary coverage, photographer timeline (with overtime cost). Each returns COMPATIBLE, CONFLICT or NEEDS_VERIFICATION with evidence and a follow-up. The chat shows this as **Detailed Enquiry Required**: conflicts first, then vendor questions ranked by priority (deal-breakers, then guest inclusion, then operations, then paperwork, then schedule), with duplicate questions merged. | No |
| E. Budget | `agents/budget.py` | Decimal-only allocation (sums exactly), quote totals (base, service, tax, fees, overtime), deposits and balances, overspend detection, and a bounded search for cheaper conflict-free vendor combinations. | **Never** |
| F. Quotation Intelligence | `agents/quotation.py` | Normalizes quotes, lists missing terms, and scores value (price 40 / inclusions 30 / completeness 20 / compatibility 10), explaining why the cheapest is not automatically best. | Optional, for extracting pasted quotes |
| G. Negotiation | `agents/negotiation.py` | Drafts inquiries and proposals whose target never exceeds the approved allocation. Sends only after approval through the email abstraction (simulated, never claims delivery), and labels simulated counter-offers. | No |
| H. Coordination | `agents/coordination.py` | Wedding task graph with deadlines relative to the event date. Detects blocked, overdue, upcoming and scheduling-conflict tasks. Generation is idempotent. | No |
| I. Contingency | `agents/contingency.py` | Cancellation, then requirements, shortlist (re-searches if fewer than 2 feasible options), capacity, dietary, availability, price, venue compatibility, re-costed budget, affected tasks, and finally a replacement proposal that waits for approval. | No |

## Planning journey (inspiration first)

**Initial carousel → select image → More like this → repeat → build mood board → Finish → analyze aesthetic → collect event details → confirm brief → multi-agent execution → final plan → modifications.**

The stage is stored on the event (`workflow_stage`: inspiration_discovery → mood_board_building → mood_board_review → style_analysis → event_requirements → event_brief_confirmation → agent_execution → final_plan → plan_modification), and each step checks it (`core/planning_workflow.py`):

- **Discovery** never asks for a venue, ZIP, guests or budget. Rounds have **10 images**; the first round shows 10 distinct aesthetics. **Select** marks an image (a "Selected" badge when you go back); then **More like this**, **Different direction**, **Add to mood board**, **Continue browsing**, **Undo**, **View mood board**, **Finish**.
- **Finish** (needs at least one saved image) analyzes the whole board, then asks you to confirm or refine the style.
- **Event requirements** appear only after the style is confirmed: a card asking only for unknown essentials (type, date, city/ZIP, guests, budget) plus optional venue type, indoor/outdoor, venue budget, budget scope, photo/video, catering, dietary, accessibility and special requests. Typing the details works too.
- **Brief confirmation** gives a summary card with **Confirm & start planning** or **Edit details**.
- **Execution** reuses the existing agents: venue/catering/photography/decor discovery (live Google with ZIP and venue-type keywords) with compatibility, budget and tasks; videographers if requested; design vendors (decorators, florists, planners, lighting, rentals) with style evidence and design checks; one approval for every inquiry draft. Confirming the same brief twice returns the stored plan without re-running agents.
- **Final plan** has 10 sections: overview, mood board and concept, palette and decor, venues, vendors with reasons, compatibility, a combined deterministic budget (each line labeled quote / estimate / benchmark), timeline, inquiries, next steps. Plus venue, vendor and approval cards.
- **Modifications** re-run only what changed: `find cheaper decorators` (re-rank by known price), `find more venues` (new venue focus), `find a different photographer`, `change the color palette to …` (design matching and all inquiries rebuilt), `increase the guest count to …` / `reduce the budget to …` (budget, checks and tasks).
- **Sessions:** each ASI:One chat session ID is logged. A new chat that starts planning ("I'm planning a …") gets a fresh event; other messages continue the latest one.

## Inspiration Studio: from "no idea" to vendors

The full journey runs inside ASI:One: **discover inspiration, find your aesthetic, build a mood board, find matching vendors, turn it into a plan.**

| Stage | What happens | Code |
|---|---|---|
| Start | "I'm planning a wedding but I don't know what decor theme I want" captures any event details in the message and shows a **diverse first round**: one real photo each of Traditional Indian, Modern minimalist, Luxury floral, Garden and Royal. Specific requests ("show me mandap decor ideas") search directly; the ASI:One LLM writes a short literal query, guarded so your own style words are kept. | `agents/inspiration_studio.py` |
| Discover | **Open** an image to get **Add to mood board**, **More like this**, **Different direction** and **Back**. Studio buttons: **Continue browsing**, **Undo**, **View mood board**, **New search**, **Finish**. More like this downloads the image temporarily and the vision model extracts palette, flowers, decor, lighting, tables, venue and architecture to build the next query. Results tagged as event scenes are ranked first. | same |
| Mood board | Explicit saves only, no duplicates, remove, rounds kept for Undo. Stored in `mood_boards` / `discovery_rounds`, so it survives restarts. | `database/` |
| Analyze | **Finish** sends up to 8 saved images to the vision model in one request and returns a collection profile (theme, palette, flowers, decor, stage, tables, lighting, venue, architecture, patterns, conflicts, suggestions, uncertainties, confidence) plus a one-sentence summary. If vision fails, the profile is clearly labeled "tags only". | same |
| Confirm | You confirm (**Looks right**) or correct it (`refine colors: emerald, gold`, `refine: more pastel, add peonies`, or the Refine form). Free-text corrections are applied to the profile by the LLM. Nothing happens to vendors until you confirm. | same |
| Vendors | Live Google Places search for **decorators, florists, planners, lighting, rentals**, de-duplicated across categories and ranked by **evidence**: words matching your style found in the vendor's own Google summary or website title and description, quoted with the source. No evidence means "No style evidence (listing only)". Prices are marked unavailable rather than invented. | `agents/design_execution.py` |
| Checks | Venue rules for hanging installations and open flame (LED fallback), florist/decorator scope overlap, lighting and rentals needs, setup time against venue access (EventOS estimate by style tier), teardown. Each returns COMPATIBLE / CONFLICT / NEEDS_VERIFICATION with evidence; unknown means verify, never assumed. | same |
| Budget | Rule-based decor estimate by style tier (minimal / standard / luxe): flowers, mandap or stage, table settings, lighting, entrance, rentals, labor and delivery, with a ±25% range. Compared with the decor allocation, with savings that keep the look. Labeled as benchmarks, not quotes. | same |
| Inquiries | One draft per top vendor carrying the style description and event details, behind one approval. Without an email provider, approval marks them "NOT sent" and lists contact details. No vendor replies are ever simulated. | `agents/negotiation.py` |

Pixabay terms: 24h caching, temporary display URLs (the board stores IDs and refreshes URLs), source and contributor shown, and the key is never exposed. Without `PIXABAY_API_KEY` the Studio uses Openverse and labels it.

## Shared event memory

All state lives in SQLite through SQLAlchemy 2. Point `DATABASE_URL` at PostgreSQL and it works unchanged: the `data` columns use the `JSON` type.

Every table carries `event_id`:

`events` (brief + current vendor selections), `inspiration_profiles`, `vendors`, `quotations`, `compatibility_evaluations`, `budget_snapshots`, `negotiations`, `bookings`, `approvals`, `tasks`, `cancellations`, `mood_boards`, `discovery_rounds`, `agent_runs` (every module invocation with status, attempts, duration and error), and `sessions` (chat sender to active event).

Modules never keep private memory. Each orchestrator step loads an `EventContext` snapshot from the database and writes its results back. That is why the contingency module can reuse the caterer requirements, shortlist, quotes, compatibility rules, budget and task graph that other modules produced earlier.

## Setup (macOS)

Requires Python 3.10–3.13. Python 3.12 is tested; system Python 3.14 is not supported by the pinned dependencies.

```bash
# 1. Install uv (or use python3.12 -m venv)
brew install uv

# 2. Get the code
cd ~/eventos-ai            # or: git clone <your-repo-url> eventos-ai && cd eventos-ai

# 3. Create the environment and install pinned dependencies
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
source .venv/bin/activate

# 4. Configure
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # paste as AGENT_SEED in .env
# then add ASI1_API_KEY, GOOGLE_MAPS_API_KEY, AGENTVERSE_API_KEY (all optional, see checklist)
```

## Run

Run all commands from the project root.

```bash
pytest -q                                   # 122 tests, offline
python demo/run_demo.py                     # 12-step demo, offline and deterministic
python demo/run_demo.py --live              # same, using your ASI1 / Google Places keys
python scripts/local_chat_test.py           # real Agent Chat Protocol round-trip between two local uAgents
python -m eventos.main_agent.agent          # start the EventOS Planner (Agentverse mailbox agent)
```

## Agentverse registration and ASI:One testing

1. **Start the agent:** `python -m eventos.main_agent.agent`. Expected log lines:
   ```
   Starting agent with address: agent1q...
   Agent inspector available at https://agentverse.ai/inspect/?uri=http%3A//127.0.0.1%3A8001&address=agent1q...
   Starting mailbox client for https://agentverse.ai
   Manifest published successfully: AgentChatProtocol
   ```
   A warning that there are not enough funds to register on the Almanac contract is expected. That is on-chain registration, which is out of scope. Registration on the Almanac **API** still succeeds.
2. **Connect the mailbox.** Pick one:
   - **Automatic:** with `AGENTVERSE_API_KEY` set, the agent calls the same SDK function as the inspector's Connect button (`uagents.mailbox.register_in_agentverse`). Look for `Mailbox connected to Agentverse using AGENTVERSE_API_KEY`. If Agentverse rejects the key, the log says so; use the manual route.
   - **Manual:** open the inspector URL from the log, click **Connect**, then **Mailbox**.
3. **Profile:** the agent publishes its name ("EventOS Planner"), description and [AGENT_README.md](AGENT_README.md), with capability keywords for discovery. On Agentverse, under **Agent Profile**, check them and optionally set a handle and avatar.
4. **Chat:** in the inspector or on the Agentverse agent page, click **Chat with Agent**. This opens chat.asi1.ai with EventOS selected. To test discovery, ask ASI:One for "an agent that can plan a wedding and check vendor compatibility".
5. Keep the process running while you chat. Messages queue in the mailbox while it is offline.

**Starter prompts:** when the agent connects its mailbox with `AGENTVERSE_API_KEY`, it publishes 4 example prompts in the Agentverse profile's `starter_prompts` field. [AGENT_README.md](AGENT_README.md) also lists the demo prompts as copyable code blocks.

**Interactive Cards** (`uagents-core` 0.4.12, `chat.cards`; verified in live ASI:One: buttons, Select and form submissions reach the agent): set `EVENTOS_ENABLE_CARDS=true` to attach cards to replies. With cards on, long lists move into cards and the text becomes a summary.

**Vendor photos:** live Google vendors show their first Google Places photo with the photographer's attribution. The photo URL is fetched with `skipHttpRedirect=true`, so the API key never appears in a URL. This needs a key with Places photo access; the Google Maps demo key returns no photos, so cards show without images. Demo vendors never get images.

| Card | When | Click sends |
|---|---|---|
| Form, "Plan a new event" / "A few more details" | New chat, or a brief with missing fields (asks only those) | `{"action": "create_event", ...fields}` |
| Custom, "Next steps" buttons | After most replies (2–4 suggested prompts) | `{"action": "say", "text": "<prompt>"}`, handled as if typed |
| Detail: event brief, budget | Brief created; budget shown | `plan` / `negotiate <category>` |
| Carousel per category (venue, catering, photography, decor) | After discovery / full plan; the text reply shrinks to a short summary | `{"action": "select", "vendor_id": ...}` |
| Review: Approve / Reject | Booking, negotiation, replacement approvals | `approve` / `reject` + approval id |

Clicks arriving as `MetadataContent` card responses, or as JSON inside `TextContent`, are both handled. Whether ASI:One renders each card kind still has to be checked in the live chat.

## Demo walkthrough

Use the prompts in [demo/demo_scenario.md](demo/demo_scenario.md) in ASI:One. `python demo/run_demo.py` runs the same script offline and prints every reply.

## Credentials checklist

| Variable | Needed for | Without it |
|---|---|---|
| `AGENT_SEED` | **Required.** Fixes the agent address. | The agent refuses to start. |
| `AGENTVERSE_API_KEY` | Automatic mailbox connection | Connect once through the inspector link. |
| `ASI1_API_KEY` | LLM extraction of briefs, quotes and inspiration; intent classification for free-form messages; image analysis | Deterministic parsers and keyword routing (recorded as `degraded` in `agent_runs` only when an LLM call was attempted and failed). |
| `GOOGLE_MAPS_API_KEY` | Live vendor discovery (Places API (New), Text Search must be enabled) | Labeled demo dataset. |
| `EVENTOS_VENDOR_SOURCE` | `auto` / `demo` / `google`. Users can also say "find vendors live" or "... demo". | `auto` |
| `PIXABAY_API_KEY` | Inspiration Studio images from Pixabay | Openverse (Creative Commons, no key), labeled |
| `EVENTOS_IMAGE_PROVIDER` | `auto` / `pixabay` / `openverse` | `auto` |
| `DATABASE_URL` | Storage location | `sqlite:///eventos.db` |

No email provider key exists, because only the simulated email provider ships.

## Data honesty rules

These are enforced in code and covered by tests:

- Every vendor carries `source` (`google_places` / `demo` / `user`), `price_basis` (`published` / `estimated` / `vendor_quoted` / `simulated`), `availability` (default `unverified`) and `verification`.
- Demo businesses are fictional, named "(DEMO)", and use `.invalid` emails.
- Google Places gives no prices. EventOS shows a category-benchmark **estimate**, labeled "not a vendor price".
- Unknown policies are always **NEEDS_VERIFICATION**, never assumed true. Evidence shows where each fact came from.
- A booking approval creates `pending_vendor_confirmation`, never "confirmed". No payments exist anywhere in the code.
- The email provider is simulated and returns `delivered=False`. Replies say "NOT sent". Vendor counter-offers are tagged `[SIMULATED REPLY]`.
- Approvals are routed deterministically (never by the LLM). They are idempotent, and a newer request for the same action supersedes the older one.
- A failed integration is recorded as `failed` or `degraded` in `agent_runs`, never `success`. A failed live search falls back to demo data and says so in the reply.

## Tests

```bash
pytest -q
```

The suite covers:
- event creation, validation, missing info and LLM fallback
- persistence and idempotent upserts
- vendor filtering and ranking, including Places parsing and failure through a mocked transport
- every compatibility rule and conflict type
- budget arithmetic, overspend detection and alternatives
- quote normalization, missing fields and value comparison
- task dependencies, overdue and conflict detection
- the full cancellation-recovery flow
- approval enforcement and idempotency
- orchestrator retries and timeouts
- the full conversation through the message handler
- chat-protocol message parsing and building

## Project layout

```
eventos/
  main_agent/   agent.py (uAgent + chat protocol), message_handler.py, formatters.py
  core/         orchestrator.py, event_context.py, execution.py
  agents/       9 specialized modules
  models/       Pydantic models (event, vendor, quotation, task, approval, booking/results)
  database/     schema.py, repository.py, session.py
  integrations/ llm_provider.py, vision_provider.py, places_provider.py, email_provider.py
  config.py
demo/           sample_event.json, sample_vendors.json, sample_quotes.json, sample_inspiration.json,
                demo_scenario.md, run_demo.py
scripts/        local_chat_test.py
tests/          122 tests
docs/           architecture.md
AGENT_README.md Agentverse profile README
```

Compared with the suggested structure, the `tools/` layer was folded into `integrations/` (providers) and `agents/` (logic) to avoid a second wrapper layer.

## GitHub publishing checklist

- [ ] `git status`: confirm `.env` and `*.db` are **not** staged (both are in `.gitignore`).
- [ ] `git grep -nE "sk-|AIza|av-" -- . ':!*.md'` finds no secrets.
- [ ] Create a public repository on GitHub, then `git remote add origin <url>` and `git push -u origin main`.
- [ ] Add the agent address and Agentverse profile link to this README.
- [ ] Record the demo video in ASI:One using `demo/demo_scenario.md`.
- [ ] Optionally add CI that runs `pytest -q`.

## Known limitations and future work

- **Planner Mode** delegation has not been verified against EventOS. **Interactive Cards** are implemented but have not yet been checked for rendering in ASI:One.
- **Image inspiration:** verified that `asi1` analyzes images sent as base64 data URLs; it only fetches remote URLs from `res.cloudinary.com`, so EventOS downloads other images (5 MB limit, up to 4 per message) and inlines them. EventOS announces `{"attachments": "true"}` at session start, as in Fetch.ai's image-agent example. Observed in live ASI:One: when EventOS is @mentioned in a general ASI:One chat, uploaded files are **not** forwarded to the agent (text only). So photos can also be added as **pasted links** (a direct image link, or a page such as a Pinterest pin, where EventOS uses the page's `og:image` preview), or through the **Add inspiration photo** form card. Each incoming message's content types are logged, to diagnose uploads in direct agent chats.
- **Live vendors carry no policy data** (Google Places has none), so their compatibility checks are NEEDS_VERIFICATION. Collecting policies from vendor replies would turn these into real results.
- **PDF quotes** are not parsed (chat is text). Pasted quote text is supported.
- **Email** is simulated. A real provider (e.g. SendGrid or Gmail API) plugs into `EmailProvider`. Inbound vendor replies are not ingested.
- The **reception timeline** is assumed to be 16:00–23:00 for curfew and photographer checks, and this is stated in every affected result. It could become a brief field.
- Task templates and budget allocations are wedding-specific. Other event types would need their own templates.
- Single-process SQLite. Use PostgreSQL via `DATABASE_URL` for multiple workers.
