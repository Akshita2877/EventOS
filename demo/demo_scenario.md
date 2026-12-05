# EventOS demo scenario (ASI:One)

## Main journey (inspiration first)
1. `I'm planning a wedding, but I don't know what decor style I want.` → 10 different looks.
2. **Select** the 2nd image → **More like this** → 10 related images. Repeat; **Add to mood board** across rounds; try **Different direction**, **Undo**, **Continue browsing**.
3. **View mood board** → **Finish mood board** → style summary → **Looks right** (or `refine: more pastel, add peonies`).
4. Fill the **Event details** card (or type `October 17, 2027 in San Jose 95112, 150 guests, budget $50,000, with videography`).
5. **Confirm & start planning** → the 10-section plan with venues, vendors, compatibility, budget, timeline and inquiries.
6. Changes: `find cheaper decorators`, `find a different photographer`, `increase the guest count to 180`, `change the color palette to emerald and gold`.

## Other features

Sample event: wedding in San Jose, California, 150 guests, $35,000, romantic garden theme, palette pastel pink / ivory / sage green.

Before recording:
- Start the agent (`python -m eventos.main_agent.agent`) and open **Chat with Agent**.
- For the full contingency story use the demo vendors: set `EVENTOS_VENDOR_SOURCE=demo`, or include "demo" in step 3. Live Google results have no policy data, so their checks show NEEDS_VERIFICATION, which is honest but less illustrative.
- Use a fresh chat, or say `new event` first.

| Step | Say this in ASI:One | What to point out |
|---|---|---|
| 1. Event creation | `I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000.` | The structured brief is created and EventOS asks **only** for the missing date. |
| 1b. | `The date is June 12, 2027. Colors are pastel pink, ivory and sage green. Some guests are vegetarian and gluten-free, and my grandmother uses a wheelchair.` | The brief is updated without repeating anything; status becomes `planning`. |
| 2. Inspiration | Attach 1–4 inspiration photos (any time, even as the very first message), or type `inspiration: soft romantic garden with blush peonies, garden roses, eucalyptus, candle lanterns and string lights` | One merged style profile; colors and theme fill the brief if missing; hints shared with discovery. |
| 2a. No idea yet | `I'm planning a wedding in San Jose on October 17, 2027 for 150 guests with a budget of $45,000, but I don't know what decor theme I want.` → **Open** a look → **More like this** (repeat) → **Add to mood board** → **Finish mood board** → **Looks right** | Diverse first round; vision-guided discovery; collection analysis; confirm/refine; real decorators, florists, planners, lighting and rentals with quoted evidence; design checks; decor estimate; inquiry drafts for approval. |
| 2b. Inspiration Studio | `find inspiration elegant garden wedding`, then **Open** an image, then **Add to mood board** / **More like this** (repeat), then **Finish mood board** | Iterative visual discovery; the vision model explains what it saw; one collection analysis feeds vendors, budget and tasks. |
| 3. Discovery | `find vendors` (or `find vendors live`) | Labeled DEMO or LIVE results; Valley Feast is EXCLUDED (capacity 120 < 150); Willow Creek ranks first on theme but is not selected because of its 22:00 curfew. |
| 4. Detailed Enquiry Required | `check compatibility` | One-line summary (conflicts / to verify / clear), then conflicts to fix first and vendor questions ordered by priority. Try `select Gilded Arch`, then `check compatibility`, to see a setup-time conflict, then `select Petal & Vine`. Try `select Almaden` to see the ranked enquiry list. |
| 5. Budget | `load sample quotes`, then `show the budget` | SIMULATED quotes; deterministic totals; **over budget by $1,910.30**; cheaper conflict-free combinations. |
| 6. Quotes | `compare catering quotes` / `compare photography quotes` | Best value vs cheapest, and missing terms (e.g. Golden Hour has no cancellation terms). |
| 7. Negotiation | `negotiate catering` | The draft stays within the approved allocation logic, and an approval is requested. |
| 8. Approval | `approve` | "NOT sent (SIMULATED)", a `[SIMULATED REPLY]` counter-offer, and the counter-offer comparison. |
| 8b. | `book catering`, then `approve <id>` | The booking is `pending_vendor_confirmation`, never "confirmed"; no payment. |
| 9. Coordination | `show tasks` | Deadlines from the event date, blocked tasks and their dependencies. |
| 10–11. Cancellation and recovery | `simulate caterer cancellation` | Numbered steps on the shared record; candidates with reasons; re-costed budget; affected tasks. |
| 12. Final approval | `approve <id>` | Replacement applied, cancellation resolved, booking pending confirmation. |
| Wrap-up | `status`, then `history` | Shared state across modules and the `agent_runs` execution log. |

When run live, the cancellation shows the real number of days until the event. `python demo/run_demo.py` moves the simulated clock to two weeks before the wedding.
