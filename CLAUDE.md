# CLAUDE.md

Alliance-lead agent for the Open English "Growth Software Engineer" technical test.
WhatsApp events (simulated) → lead resolution → alliance attribution → routing to an executive or a
supervisor queue → AI intake (name + email) → post-conversation extraction (5 fields) → funnel report.

Dataset: `data/`, all synthetic. Field docs: `data/README.md`.
Why things are built the way they are: `docs/DECISIONS.md` (read it before changing behaviour).

## Commands
```
uv sync
uv run pytest                                   # no API key needed (fake / recorded LLM)
uv run leads seed                               # load alliances, executives, numbers, existing leads
uv run leads replay                             # replay data/webhook_events.jsonl through the intake
uv run leads report                             # funnel by stage / alliance / executive + queues + cost
uv run leads eval --file data/conversations_eval.jsonl --runs 3   # extraction evaluation
uv run leads sweep --as-of <ISO>                # close idle conversations, escalate stalled ones
uv run leads serve                              # webhook + dashboard + chat simulator on :8000
```

## Architecture rules (do not break)
- `src/leads_agent/core/` is PURE: no IO, no sqlite, no FastAPI, no LLM calls. Business rules are plain
  functions (`attribution`, `routing`, `phones`, `emails`, `price_parser`, `guardrails`, `intake_fsm`).
- All SQL lives in `store/` (`repo.py`: writes and lookups; `report_queries.py`: report reads). Nothing else
  imports `sqlite3`, writes SQL or calls `repo.sql()`. `tests/unit/test_architecture.py` enforces these rules.
- `service/process_event.py` is the single orchestrator; webhook, worker and replay all call it.
- Never call `datetime.now()` in logic. Pass `now` (or the event timestamp) as an argument. Replay must be
  deterministic: running the file twice must leave an identical canonical dump of the business tables.
- Idempotency key is `wa_message_id`, NOT `event_id` (redeliveries get a new `event_id`).
- Phones: exact match after normalization only. Never fuzzy-match phones or names. Email (normalized) is
  the identity key; phone is a lookup hint.
- The LLM never receives CRM data, has no tools, and its output passes `core/guardrails.py` before it is
  "sent". On timeout / 429 / invalid JSON / guardrail failure → fall back to a template reply.
- Lead name comes only from what the lead typed, never from WhatsApp `profile_name`.

## Working rules
- Every new assumption → one row in `docs/DECISIONS.md` (Part 2) AND a case in `tests/golden/`.
- Tests default to the fake / recorded LLM. Live Qwen is only used by `leads eval` and recording.
- Never send real messages or add real personal data. Everything is synthetic.
- Code and README in English; the study guide is Spanish. Style: ruff, type hints, pydantic v2.
- Config only through `config.py` (env prefix `LEADS_`, see `.env.example`). Never commit `.env`.
- Do not `git init` / commit unless the user asks.
