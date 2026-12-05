# EventOS architecture

## Request lifecycle

```mermaid
sequenceDiagram
    participant User as User (ASI:One)
    participant AV as Agentverse mailbox
    participant Agent as EventOS Planner uAgent
    participant H as MessageHandler
    participant Core as EventOS Core
    participant DB as SQLite (shared memory)

    User->>AV: ChatMessage("plan everything")
    AV->>Agent: deliver envelope
    Agent->>User: ChatAcknowledgement
    Agent->>H: handle(sender, text, card selection, images)
    H->>DB: sessions[sender] -> event_id
    H->>Core: plan(event_id)
    Core->>DB: load EventContext
    par 4 categories
        Core->>Core: vendor discovery (venue, catering, photography, decor)
    end
    Core->>DB: upsert vendors, auto-select (compatibility-aware)
    Core->>Core: compatibility rules
    par independent
        Core->>Core: budget + alternatives
        Core->>Core: task graph
    end
    Core->>DB: results + agent_runs
    H-->>Agent: Reply(markdown, cards)
    Agent->>User: ChatMessage(TextContent, [MetadataContent cards], EndSessionContent)
```

## Orchestrator responsibilities (`eventos/core/orchestrator.py`)

| Concern | Implementation |
|---|---|
| Shared state | `load_context(repo, event_id)` builds an `EventContext` (brief, selections, vendors, quotes, bookings, latest compatibility, inspiration, tasks, pending approvals). |
| Dependencies | `evaluate_compatibility` auto-runs discovery if no vendors exist. `budget_report` re-runs compatibility so extra costs (external-vendor fee, overtime) are current. Discovery, negotiation, booking and tasks require a complete brief (`UserInputError` names what is missing). |
| Concurrency | Discovery searches the 4 categories with `asyncio.gather`. `plan()` runs budget and task generation in parallel after compatibility. |
| Reliability | `execution.run_step` wraps every module call with a timeout, optional retries with backoff, and an `agent_runs` record (`success` / `degraded` / `failed`). User errors are not retried. |
| Approvals | `_new_approval` creates short ids such as `3C70` and supersedes older pending approvals for the same action and category. `decide` validates ownership and status, so it is idempotent, then dispatches to `_apply_booking`, `_apply_negotiation` or `_apply_replacement`. |
| Commitments | Bookings start as `pending_vendor_confirmation`. Negotiation sends go through `EmailProvider`. Nothing pays or confirms anything. |

## Compatibility-aware auto-selection

After discovery the Core proposes one vendor per category, in the order venue, catering, decor, photography. For each category it picks the best-ranked vendor that has no CONFLICT with the vendors already chosen.

Example from the demo: Willow Creek Conservatory ranks first for a "romantic garden" theme, but it has a 22:00 curfew (against an assumed 23:00 finish), and it also bans outside caterers. EventOS proposes Rosewood Garden Estate instead and explains why Willow was skipped. User selections and active bookings are always kept.

## Contingency flow (`simulate_cancellation` + `ContingencyAgent.build_plan`)

1. Record a SIMULATED `CancellationEvent`, after capturing the cancelled vendor's real cost and the pre-cancellation budget.
2. Mark the booking `cancelled_by_vendor`, void the quote, and remove the vendor from the shortlist and selection.
3. Load the requirements from the brief (guests, dietary needs, venue).
4. Check the shortlist. If fewer than 2 feasible alternatives remain, run a new search for that category.
5. For each candidate: run the compatibility rules against the current venue and other selections, check capacity and dietary coverage, label availability honestly, and compute cost from its quote or labeled estimate.
6. Rank by feasibility, then cost impact. Re-cost the full budget and find the affected tasks (transitive dependents).
7. Create an `apply_replacement` approval. Only after approval does EventOS update the selection, create a pending booking, resolve the cancellation and reopen dependent tasks.

## Provider abstractions (`eventos/integrations`)

| Interface | Live implementation | Fallback |
|---|---|---|
| `LLMProvider` | `ASI1Provider` (OpenAI client, `https://api.asi1.ai/v1`, model `asi1`) | `NullLLMProvider` (rules) |
| `VisionProvider` | `ASI1VisionProvider` (image_url content part) | ask for a text description |
| `DiscoveryProvider` | `GooglePlacesProvider` (`POST places:searchText` with field mask) | `DemoVendorProvider` |
| `EmailProvider` | (add a real provider here) | `SimulatedEmailProvider` (never delivers) |
