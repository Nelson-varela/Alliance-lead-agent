# Alliance leads agent

Every alliance QR conversation becomes a CRM lead tied to an alliance and an executive, with a supervisor view.
All decisions and assumptions, each pinned by a test: [docs/DECISIONS.md](docs/DECISIONS.md).

## Run it (under 10 minutes, no API key)
Needs [uv](https://docs.astral.sh/uv/getting-started/installation/) (it fetches Python 3.11+); macOS, Linux or Windows.
```bash
git clone https://github.com/Nelson-varela/Alliance-lead-agent.git && cd Alliance-lead-agent
uv sync
uv run pytest                  # 343 tests, offline
uv run leads replay --fresh    # seed the CRM + replay data/webhook_events.jsonl
uv run leads replay            # again: 0 processed, 147 duplicates, same end state
uv run leads report            # funnel by alliance / executive / QR source, queues, cost
uv run leads serve             # http://127.0.0.1:8000: dashboard, chat simulator, demo buttons
```
Offline without a `.env`. Model, `leads eval`, demo script: [docs/DEMO.md](docs/DEMO.md). Windows blocks `leads.exe`? `uv run python -m leads_agent.cli …`

**Time spent:** about 5 hours. **AI tools:** Claude Code wrote most of the code and tests; I reviewed it and can explain
and change every line. **Unfinished:** see the last section.

## Results and stack
- **Replay:** 70 scans → 39 leads → 33 with an executive, 4 waiting, 2 supervisor, 1 support; **unowned = 0**. Flyer QRs convert 92% scan→lead, webinar 42%.
- **Extraction** (`qwen3.8-flash`): 12/12 on the eval set over 3 runs (it shaped the prompt); **11/12 blind** on 12 conversations written later ([eval/reported/](eval/reported/)).
- **Speed:** 500 people at once all get a first reply in under 35 s (2 s model); 13 chat slots in Brazil are the bottleneck.
- **Stack:** Python + FastAPI, SQLite as the CRM. Pure rules in `core/`, all SQL in `store/`, one orchestrator; a test enforces the layers.

## Assumptions (situation → rule; all 29 in DECISIONS.md)
- Same `wa_message_id`, new `event_id`, out of order → dedupe on the WhatsApp id; latest valid value (by `sent_at`) wins.
- Phones in many formats (MX `521…`), colliding names → E.164, **exact** match only; never match names; name only from the lead's text.
- Carla changes number, email in capitals → the normalized email is the identity, the phone a hint.
- Typo `ALTAVSTA`, unknown `XYZ123`, a company named → exact code beats fuzzy; unknown → supervisor; company if the country matches.
- Ended or paused alliance → lead kept, supervisor queue, no discount promised.
- Sofía scans another alliance's QR; Paola's executive left → the fresh signal wins; owner = *current* alliance owner.
- Webinar: 40 people, E06 holds 5 → all owned at once; overflow to a same-market colleague, else the owner's FIFO.
- No close or sale events → "sold" only by an explicit `close(won)`; historical statuses apart.
- Injection, support request, audio → the LLM has no data or tools; support queue outside the funnel; QR attributes audio.

## Decisions and trade-offs
- **LLM inside a state machine.** Code picks the step, the LLM words it, guardrails check it, templates cover failures: less natural, but injection-safe and the first reply never waits on the model.
- **Lead created at name + email:** no merge code, no nameless records; every conversation still stored and owned.
- **Extraction split.** The LLM picks labels and quotes the offer; code parses the price, drops quotes not in the chat.
- **Webhook answers 202; 32 in-process queues by contact:** order per person, parallel across people; not durable.

## Cost per conversation (rates of 2026-12-06, in `config.py`)
- **Model:** `qwen3.8-flash` ($0.15 / $0.47 per 1M tokens): ~4 intake calls + 1 extraction ≈ **$0.0008**.
- **WhatsApp:** only business→user messages are billed: **$0.0085 MX, $0.0068 BR, $0.0113 LATAM** per service reply (from summaries of Meta's card: confirm; add the BSP fee).
- **Replay: $0.030 per lead** (webinar ~4×: silent scans land on it). **Full lifecycle** (~8 outbound, assumed): **$0.06–0.09**; messages dominate.

## Rollout, measurement, rollback
QRs point at a redirect we control (counts scans, switches alliances without reprinting). Pilot a flyer alliance, then a
webinar, behind a per-alliance flag; watch p95 first reply, time to executive, unowned = 0, the funnel, cost per lead and
sampled extractions. Rollback: flag off → back to the executive's number; data stays in the CRM.

## What I cut, and what comes next
**Cut:** real WhatsApp/BSP (out of scope), an executive mobile UI (a BSP shared inbox), auth, audio transcription, timers
(sweeps run on demand), a durable queue (a crash loses queued events). **Next, in order:** 1. durable queue + Postgres;
2. BSP integration; 3. timers: silent-executive escalation, a nudge in the free 24 h window; 4. email verification before
linking a new phone, PII minimisation, LGPD review; 5. webhook signature check.
