# EventOS Planner

**Every event. One intelligent system.** EventOS plans and coordinates weddings (and other events) end to end: it turns a plain description into an event brief, finds vendors, checks that they can work together, manages the budget and quotes, drafts negotiations, tracks tasks, and recovers when a vendor cancels.

## What I can do
- **Event brief**: understand "romantic garden wedding in San Jose for 150 guests, $35,000 budget" and ask only for missing details (date, guest count, budget, location).
- **Inspiration**: turn a style description (colors, flowers, decor) into a style profile used for vendor ranking.
- **Vendor discovery**: venues, caterers, wedding photographers, florists/decor, from live Google Places listings or a labeled demo dataset.
- **Compatibility engine**: checks external-catering rules, kitchens, setup access, delivery windows, curfews, insurance, capacity, dietary needs and photographer coverage. Each check returns COMPATIBLE, CONFLICT or NEEDS_VERIFICATION, with evidence.
- **Budget**: deterministic allocation, quote totals with tax, service charges and fees, overspend detection, and cheaper conflict-free alternatives.
- **Quote comparison**: normalizes quotes, flags missing terms, and explains value rather than just picking the cheapest.
- **Negotiation**: drafts vendor inquiries and proposals within your budget. Nothing is sent without approval.
- **Task coordination**: deadlines and dependencies (e.g. venue, then decor plan, then floor plan).
- **Cancellation recovery**: finds and checks a replacement vendor, re-costs the plan, and asks you to approve.

## Try these prompts
Copy a prompt into the chat, in this order:

**1. Describe your event**
```
I want to plan a romantic garden wedding in San Jose for 150 guests with a budget of $35,000.
```
**2. Add the missing details**
```
The date is June 12, 2027. Colors are pastel pink, ivory and sage green. Some guests are vegetarian.
```
**3. Build the whole plan**
```
plan everything
```
**4. Compare quotes and negotiate**
```
load sample quotes
```
```
compare catering quotes
```
```
negotiate catering
```
**5. Test cancellation recovery**
```
simulate caterer cancellation
```
**6. See where things stand**
```
status
```

Shortcut: `use sample event` loads a complete sample wedding in one step.

## Safety
I never book, pay or email a vendor without your explicit approval. Demo, simulated and estimated data are always labeled. Availability is never assumed confirmed.

Keywords: wedding planner, event planning, venue finder, catering, wedding photographer, florist, budget planner, vendor compatibility, quotation comparison, event coordination, contingency planning
