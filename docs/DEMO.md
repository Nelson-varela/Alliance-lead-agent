# Demo and model setup

## Using a model (optional)
```bash
cp .env.example .env
# edit .env: LEADS_LLM_MODE=live and LEADS_LLM_API_KEY=<key>
# any OpenAI-compatible endpoint works; the defaults point at Alibaba Qwen (LEADS_LLM_BASE_URL, LEADS_LLM_MODEL)
uv run leads eval --file data/conversations_eval.jsonl --runs 3      # extraction scores -> eval/results/
uv run leads eval --file data/conversations_heldout.jsonl --runs 3   # conversations written after the prompt
```
With a model, the chat simulator replies through it (streamed), closing a chat runs the extraction, and the dashboard shows
real latency and token cost. Without one, `leads eval` says so and stops. Earlier runs: [eval/reported/](../eval/reported/).
`leads replay` also uses the model when `.env` says `live`, so keep `fake` (the default) for the replay numbers in the README.

## A 5-minute walk-through (`uv run leads serve`, then http://127.0.0.1:8000)
1. **Replay sample file** (header). The dashboard fills: funnel, queues, executive load, webinar vs flyer, cost.
2. **Run reliability checks** (dashboard). Three checks on the CRM itself, each with evidence and links:
   a message delivered twice is stored once; one person writing from two phones stays one lead; everything delivered
   again, late and out of order, leaves the same database fingerprint.
3. **Chat simulator** tab. Pick a QR, write as a lead (name, then email), watch the AI reply and the handoff.
   Change the phone with *new person* and type the same email in capitals: the Leads tab shows one lead with two phones.
4. **Conversations** tab. Reply as the executive, reassign, close as *Sold* or *Lost*. With a model, the 5 extracted
   fields appear under the transcript, next to the human outcome.
5. **Run webinar burst** (dashboard). Up to 500 fictional people scan one webinar QR at once; first-reply times, where
   they ended up, and links to their conversations. Saved in the CRM by default so they can be checked.
6. **Waiting for an executive** (dashboard). Oldest wait per executive; move the oldest chats to someone with room.
7. **Delete all data** (header) brings back a freshly seeded CRM.

All people the demo buttons create are fictional (`example.com` emails, numbers nobody owns). Nothing is ever sent.

## Command line
```bash
uv run leads sweep --as-of 2026-11-20T00:00:00Z   # stalled intakes -> supervisor, old ones expire
uv run leads report                               # the same numbers as the dashboard, as text
```
