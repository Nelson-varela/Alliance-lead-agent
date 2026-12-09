# Alliance leads agent

Every WhatsApp conversation from an alliance QR becomes a lead in the CRM, tied to an alliance and an executive,
with a supervisor view. Architecture and all 25 assumptions (each pinned by a test): [docs/DECISIONS.md](docs/DECISIONS.md).

## Run it (under 10 minutes, no API key needed)
```bash
uv sync
uv run pytest                      # 343 tests, offline: behaviour + architecture rules
uv run leads replay --fresh        # seed the CRM + replay data/webhook_events.jsonl
uv run leads replay                # again: 0 processed, 147 duplicates, same end state
uv run leads report                # funnel by alliance / executive / QR source, queues, cost
uv run leads serve                 # http://127.0.0.1:8000  dashboard, chat simulator, supervisor actions
cp .env.example .env               # LEADS_LLM_MODE=live + LEADS_LLM_API_KEY (Qwen, OpenAI-compatible)
uv run leads eval --file data/conversations_eval.jsonl --runs 3
```
**Time spent:** about 5 hours. **AI tools:** Claude Code wrote most of the code and tests; I reviewed the code and can explain and change it.
**Unfinished:** see "cut" and "next".

## Results
- **Dataset replay:** 70 scans → 39 leads → 33 with an executive, 4 waiting in E06's FIFO, 2 in the supervisor queue, 1 support. **Unowned = 0.** Loads E01–E06 5/5, E08 3/3. Webinar: 40 scans → 10 leads. Flyer QRs convert 92% scan→lead, webinar QRs 42%.
- **Extraction** (`qwen3.8-flash`, 12 labelled rows, 3 runs): **12/12 rows fully right, every field 100%** (`leads eval`). That set shaped my prompt, so it is optimistic. On 12 **new synthetic conversations** I wrote afterwards (`data/conversations_heldout.jsonl`): **11/12** on the first run; the miss was my price parser picking the converted currency ("180 dólares … equivale a 190.000 pesos argentinos"), fixed and pinned by a test. One error = 8 points.
- **Backups:** if the main model hits quota/429/timeout the next one answers automatically (cooldowns, same-model retry on network blips); with all models down, templates and a regex baseline keep the chat going. Backups scored 11–12/12.
- **Speed:** model answers in ~1.3–3 s (p50/p95 on the dashboard); 500 people writing at once all get a first reply in under 35 s with a 2 s model (dashboard button *Run webinar burst*; the people are saved in the CRM so they can be checked); if the model fails twice (5 s timeout each) a template goes out, so the first reply stays under ~15 s.

## Stack and why
Python + FastAPI + SQLite as the CRM stand-in, all SQL in `store/`. External service rather than Salesforce: it runs in minutes, tests offline and changes quickly live; swapping the CRM means rewriting one package.

Layers: `core/` (business rules as pure functions) ← `llm/` and `store/` ← `service/` (`process_event` is the one orchestrator for webhook, worker and replay) ← `api/` and `cli.py`. `tests/unit/test_architecture.py` fails if a dependency points the wrong way or SQL leaks out of `store/`.

## Assumptions (the ones that matter; the rest are in DECISIONS.md)
| Situation in the data | Rule |
|---|---|
| Same `wa_message_id`, new `event_id`; events out of order | Idempotency key = WhatsApp id; slots ordered by `sent_at`, latest valid wins |
| Phones typed many ways; MX mobiles arrive as `521…`; names collide | Normalize to E.164, **exact** match only, never match on name; name only from what the lead typed |
| Carla changes number, email in capitals + space | Normalized email is the identity key; phone is a hint |
| Typo `ALTAVSTA`; unknown `XYZ123`; "I work at Banco Pacifico Sur" | Exact code beats fuzzy; unknown → supervisor; company name routes only if the phone's country matches, flagged *unverified* |
| Ended/paused alliance with a live QR | Lead kept, supervisor queue, no discount promised |
| Sofía (A002) now scans NORTENA; Paola's owner left; Héctor continues a chat | A fresh signal beats the old alliance; owner = *current* alliance owner; a known customer is never re-asked |
| Webinar: 40 people, E06 holds 5 | Owner ≠ capacity: everyone has an owner at once; overflow to a same-market colleague, else the owner's FIFO |
| Prompt injection (evt_0060) | LLM only words replies inside a state machine, has no data or tools, and passes guardrails |
| No close/sale events | "Sold" only through an explicit `close(won)`; the CRM's historical statuses are reported apart |
| Support request; orphan lead L-0007; audio first message | Support queue outside the funnel; `seed` repairs inherited data; audio stored, "please write", attribution from the QR |

## Decisions and trade-offs
- **LLM inside a state machine, not a free agent.** Code decides the next action; the LLM words it. Less natural chat, but safe against injection and the first reply never depends on the model.
- **Regex baseline + LLM.** Replay is deterministic and the suite runs offline; the offline path misses unusual phrasings, the LLM covers them.
- **Lead created when name + email exist**, not at message one: no merge code, no 30 nameless records per webinar. Every conversation is still stored and queued from the start.
- **Extraction split.** The LLM picks labels and quotes the final offer; code parses amount/currency/period and drops quotes absent from the transcript. It runs when a conversation is closed.
- **Webhook answers 202, 32 in-process queues partitioned by contact.** Order per person, concurrency across people. Not durable.

## What I cut, and why
Real WhatsApp/BSP integration (out of scope); executive mobile UI (executives would reply through a BSP shared inbox); auth; audio transcription; a durable queue (the in-process one loses events on a crash: first thing to replace); automatic timers (sweeps run on demand with an explicit clock).

## Cost per conversation (rates checked 2026-12-06; kept in `config.py`)
- **Model:** `qwen3.8-flash` at **$0.15 / $0.47 per 1M input / output tokens** (Alibaba, official). About 4 intake calls + 1 extraction ≈ **$0.0008 per conversation** (measured: $0.00025 per extraction).
- **WhatsApp:** Meta bills only delivered business→user messages; user messages are free. Service replies inside 24 h: **$0.0085 MX, $0.0068 BR, $0.0113 rest of LATAM** (rate card of 2026-10-01; the first 1,000 per number each month are free and not netted out). Meta publishes country rates only as downloadable files, so these come from third-party summaries: **confirm them and add your BSP's fee** (`bsp_usd_per_message`).
- **Measured on the replay (intake only):** $0.0166 per conversation, **$0.030 per lead**. A webinar lead costs ~4× a conversation because the scans that never answer land on it.
- **Full lifecycle, assumption:** about 15 messages, 8 outbound → **≈ $0.06–0.09 per conversation**. Messages dominate, not the model.
- Lead data goes to an Alibaba endpoint: needs region/DPA review (LGPD) before production.

## Rollout, measurement, rollback
Point QRs at a redirect we control (counts real scans; switches an alliance on/off without reprinting). Pilot one flyer alliance, then one webinar, behind a per-alliance flag. Watch p95 first reply, time to executive, unowned = 0, scan→lead→handoff→sold, cost per lead, a weekly sample of extractions. Rollback: flag off → redirect to the executive's number as today; stored conversations stay in the CRM.

## Next, in priority order
1. Durable queue + Postgres, persist the raw event before the 200. 2. BSP integration and executive replies through the company number. 3. Timers: silent-executive escalation and one nudge inside the free 24 h window (most webinar scans never leave a name). 4. Rate limit per contact and PII minimisation before the LLM call. 5. Bulk reassignment beyond the waiting line (all chats of an executive, by alliance).
