# Decisions and assumptions

Part 1 is the architecture: what we chose, what we rejected, the trade-off, and how to change it.
Part 2 is the assumption table: the dataset situation that forced a rule, the rule, and the test that pins it.
The README summarises both and links here. Updated as the code is written.

---

## Part 1 — Architecture decisions

### D1. External service + SQLite as the CRM stand-in
- **Context.** The brief allows Salesforce-native or an external service against a CRM API or a local stand-in. A reviewer must run it in under 10 minutes, and we must change it live.
- **Decision.** Python + FastAPI service. SQLite (stdlib `sqlite3`) plays the CRM. All SQL is in `store/` (`repo.py` for writes and lookups, `report_queries.py` for report reads); `tests/unit/test_architecture.py` enforces it.
- **Rejected.** Salesforce Developer Edition (needs a screen recording, hard to test and to edit live); SQLAlchemy ORM (more code to defend, no benefit at this size).
- **Trade-off.** SQLite has one writer. Fine for the slice and for 2,000 conversations a month. A file database runs in WAL mode: with one fsync per write a 500-person burst took ~70 s just to store; with WAL it takes seconds (`tests/unit/test_store_pragmas.py`).
- **To change.** Replace the `store/` package with a Postgres or Salesforce implementation of the same `Repo` methods. Nothing else writes queries.

### D2. Functional core, thin imperative shell
- **Context.** The live review changes requirements. Whatever changes must be a small, local edit.
- **Decision.** Business rules are pure functions in `core/` (attribution, routing, phones, emails, price parsing, guardrails, intake FSM). The shell (`service/`, `api/`, `store/`) only wires IO around them.
- **Rejected.** Five ports/adapters plus Strategy classes: more files to explain, same change points.
- **Trade-off.** Fewer seams for swapping infrastructure, so only the LLM has a Protocol (it is the one dependency that is genuinely swapped: fake / recorded / live).
- **To change.** Edit one function and its unit test.

### D3. AI agent = LLM inside a deterministic state machine
- **Context.** The brief wants an AI agent that collects name and email in conversation. The data has off-script turns ("¿me aplica el descuento?", "no sé cuál es el código", a prompt injection).
- **Decision.** One structured LLM call per turn returns `{reply, name, email, intent, code_or_company}`. The FSM (`core/intake_fsm.py`) owns the transitions and tells the LLM the `next_action`. The reply passes `core/guardrails.py` (length, language, no prices/percentages/"descuento"/"gratis", no emails or phones other than the lead's). On timeout (~5 s), 429, invalid JSON or a guardrail failure we send a template reply.
- **Why safe.** The LLM has no tools and no CRM data, so an injection has nothing to leak; the FSM, not the model, decides routing.
- **Rejected.** Template-only bot (reads as a form, fails off-script turns); free-form agent with tools (injection surface, non-deterministic).
- **Trade-off.** One LLM call per inbound message costs money; the fallback guarantees the sub-minute first reply even when the LLM is down.
- **To change.** New slot = add it to the slot list, the pydantic schema and the prompt.

### D4. Idempotency by `wa_message_id`, deterministic offline replay
- **Decision.** `inbox_events.wa_message_id` is UNIQUE; a repeat is a no-op. Replay processes the file in `received_at` order; `sent_at` only orders the transcript and decides "latest valid slot wins". Replay is deterministic in the default offline mode (`LEADS_LLM_MODE=fake`: regex baseline and templates). A `recorded` mode can replay saved model answers keyed by (wamid, prompt_version), but no recording is committed: with a live model the wording of replies may differ between runs, the routing does not.
- **"Same end state"** means an identical canonical dump of the business tables (stable IDs, no processing timestamps).
- **Rejected.** Deduping on `event_id` (redeliveries have new ones).

### D5. Ownership ≠ capacity ≠ handler
- **Decision.** `alliance_owner_id` (who owns the alliance) vs `handler_exec_id` (who handles this chat). At handoff: active owner with a free slot → owner; else the least-loaded active executive of the same market with a free slot (overflow, switchable); else the owner's FIFO ordered by `ready_at`. Chats stay open until an explicit `close`. Historical CRM leads do not consume capacity.
- **Why.** Every lead gets an accountable person instantly (zero unowned), while `max_concurrent_chats` only limits simultaneous chats.

### D6. Invariant: nothing is ever unowned
- Every conversation sits in exactly one queue (`ai_intake`, `exec`, `exec_waiting`, `supervisor`, `support`, `closed`) and has an active accountable human. Asserted in the golden test; the report prints `unowned=0`.

### D7. Attribution by precedence
1. QR `referral_ref`; 2. exact code anchored to "código/codigo/code" or an uppercase token; 3. company name normalized and corroborated by the phone's country; 4. fuzzy code (difflib, single candidate); 5. the previous lead's alliance. A fresh alliance signal beats the prior lead's alliance.
- **Rejected.** Fuzzy first-then-overwrite logic; matching bare words like "horizonte" or "valle" that appear in normal speech.

### D8. Alliance status → action
- `active` → normal routing. `paused` / `ended` → supervisor queue, no discount promised, counted as a renewal signal.

### D9. Funnel definitions
- `scanned` (one per conversation, not per message) → `lead` (name + email) → `handed_off` → `sold` (explicit `close(outcome=won)`). Historical converted/student leads are shown separately so cohorts are not mixed. Dimensions: alliance, executive (handler and owner), QR source (W-/D-/typed/company/prior). Extra: time to first reply, time to executive.

### D10. Qwen through an OpenAI-compatible client
- `base_url` and `model` in config; temperature 0; JSON mode; pydantic validation; one retry. Privacy: lead PII goes to an Alibaba endpoint, which needs a region / DPA review (LGPD) and data minimisation before production.

**Update (fallback).** `LiveClient` takes an ordered model list (`LEADS_LLM_FALLBACK_MODELS`). Quota/auth errors (400/401/403/404) cool a model down for 10 min, 429/timeouts/bad JSON for 20 s; when everything is cooling it still tries, soonest-recovering first. Network errors (`APIConnectionError`, seen as intermittent local DNS failures) are retried twice on the same model and set no cooldown. `enable_thinking=false` is sent only to `qwen*` models (others reject it with a 400). Extraction prompt v2 states that agreeing to a plan without paying is `purchased=false, timing` (found with `qwen4-35b-a3b` on conv_008). Backup results on the eval set: deepseek-v4.1-flash 12/12, kimi-k3 12/12, qwen4-35b-a3b 11/12 (v1). Pinned by `tests/unit/test_llm_fallback.py`.

### D11. Scale path
- A 500-person webinar over 15 minutes is ~2.2 msg/s; at ~1.5 s per LLM call that needs ≥4 calls in flight, so `AsyncOpenAI` plus 32 asyncio queues partitioned by crc32(wa_id) (`api/dispatcher.py`): order per contact, concurrency across contacts. The webhook validates, queues and answers 202; the event reaches `inbox_events` when its queue processes it, so it is not durable (D17). Measured worst case: 500 people writing at the same instant with a 2 s model all get a first reply in under 35 s (dashboard *Run webinar burst*). Production: managed queue (SQS/Redis) partitioned by wa_id + Postgres, raw event persisted before the 202.

### D12. "Hot" known customers skip the capacity check
- A known lead whose current owner is also the alliance owner (Héctor continuing his chat with Mariana) is a conversation that already exists on that executive's side, so it does not wait for a free slot. A known lead who changes owner (Sofía, Paola) is **not** hot: it is new load for the new owner.
- Where: `process_event._route_and_hand_off` (`hot=`) and `core/routing.choose_handler`.

### D13. When an executive leaves, move the ALLIANCES first
- Order in `actions.deactivate_executive`: alliances → open chats → leads. If only chats and leads moved, every new lead of that alliance would still land on the person who left. An alliance goes to the least-loaded active colleague of the same market (fewest alliances owned, then id); with nobody available the conversation goes to the supervisor with `no_active_executive`.
- Found by a failing test, not by design: keep that test.

### D14. Funnel by executive = alliance owner; "handler" shown separately
- Scans exist before anyone handles the chat, so they belong to the alliance owner. The handler view shows who holds the chat now (differs on overflow or reassignment).

### D15. Late evidence re-routes a parked lead
- A lead parked as `unmatched` / `unknown_code` is re-attributed and routed when a late message (a QR scan sent before the name/email but delivered after) finally identifies the alliance. Handed-off conversations are never re-routed automatically.

### D16. One greeting per burst; two-word names; stalled intake goes to the supervisor
- Two messages within 2 s asking the same thing get one reply (A3). It was 10 s, which swallowed the reply to a lead who answered quickly in the simulator. A name needs at least two words (a single first name is asked again). `sweep` moves intakes idle ≥30 min to the supervisor (`incomplete_lead`): executives still only receive complete leads, nobody is forgotten.

### D17. Known limits, said out loud
- The in-process webhook queue is not durable (a crash after the 202 loses queued events); the fix is to persist the raw event before answering.
- `first_reply` in a replay is simulated time (0 s); the real p95 must come from live webhook timing.
- Prices in `config.py` were checked on 2026-12-06; the per-country WhatsApp rates come from third-party summaries of Meta's card and must be confirmed.
- The offline baseline understands a bare name ("yolanda ibarra") only after the question was asked; the shuffled-arrival test documents the two contacts where order matters.
- No auth and no webhook signature check (`X-Hub-Signature-256`): the slice runs on localhost with synthetic data. Linking a new phone to a lead on an unverified email (A6) lets someone who knows another person's email attach to their lead; production verifies the email or sends the match to the supervisor.

### D18. Streaming the reply (simulator) and measuring model latency
- **Streaming.** `POST /api/simulate/stream` returns NDJSON (`delta` / `reset` / `final`). `LiveClient` streams only when a sink is registered for that call key (`llm/streaming.py`), so the LLM Protocol, `process_event` and replay do not change. The model answers JSON, so `ReplyExtractor` forwards only the characters of the `"reply"` field as they arrive.
- **Guardrails still decide.** They run on the complete reply before it is stored. The streamed text is a live preview: the `final` event carries the stored reply and replaces the preview when a guardrail swapped it for a template. Template replies (fake mode, errors) are typed out by the UI. A model that fails mid-stream sends `reset` and the backup starts over.
- **Real WhatsApp cannot stream** (a message is delivered whole), so this is a simulator feature; the production path is unchanged.
- **Latency.** `llm_calls` stores `latency_ms` (wall time of the call that answered) and `ttft_ms` (time to first token). The report gives p50 / p95 / max per model (`llm_latency`). Conversation-level times (first reply, time to executive) come from event timestamps, so in a replay they are simulated. Old databases get the two columns added on startup. Pinned by `tests/unit/test_streaming.py`.

### D19. Extraction runs when a conversation ends; cost is model + WhatsApp
- **Trigger.** Closing a chat (`close` action / API) calls `actions.extract_conversation`, which stores the 5 fields (+ `purchased`) in `extractions`; `POST /api/conversations/{id}/extract` re-runs it. Without an LLM it stores nothing and never makes the close fail. The eval set (`leads eval`) measures the same function.
- **Held-out check.** `data/conversations_heldout.jsonl` has 12 synthetic conversations written after the prompt was tuned. First run 11/12; the miss was the price parser taking the *converted* currency, so `detect_currency` now picks the marker nearest the chosen amount (test in `test_price_parser.py`). The 12/12 after the fix is no longer blind.
- **Cost.** Model tokens at the configured price + delivered business-to-user WhatsApp messages at Meta's service rate per market (user messages are free; the 1,000 free messages per number per month are not netted out). Reported per conversation, per lead, per QR source and per alliance. The per-country WhatsApp rates come from third-party summaries because Meta's own card is a downloadable file: confirm before quoting.
- **Which QR works better.** Scan to lead to executive by source, plus the cost per lead of each (webinar scans that never answer land on the webinar's leads).

### D20. Demo tools and supervisor actions
- **Why.** The brief scores reasoning in a live review; each claim should be provable on screen, on the CRM itself, not only in tests.
- **Reliability checks** (`service/reliability_demo.py`): a message delivered twice, one person from two phones, and every event redelivered late and out of order, through the same `process_event` as the webhook, with the evidence (ids, counts, a fingerprint of `canonical_dump`).
- **Webinar burst** (`api/routes/loadtest.py`): N fictional people (`example.com`, numbers nobody owns) scan one webinar QR at once and answer the agent. Saved in the CRM by default so they can be inspected; each run uses new people so a second run is not all duplicates. The model is a free stand-in with a chosen latency unless the real one is asked for.
- **Waiting for an executive**: the oldest wait per executive and a bulk move of the oldest waiting chats (A29). **Leads** tab: every lead with phones, owner, status and latest conversation. **Delete all data**: wipe and re-seed.
- **Trade-off.** These are demo endpoints without auth; in production they would be behind a supervisor role or switched off.

---

## Part 2 — Assumptions and the tests that pin them

Tests: G = `tests/golden/test_replay_golden.py`, A = `tests/unit/test_attribution_routing.py`, P = `tests/unit/test_phones_emails.py`,
S = `tests/unit/test_signals.py`, F = `tests/unit/test_fsm_guardrails.py`, X = `tests/unit/test_actions_api.py`.

| # | Situation (event) | Rule | Test |
|---|---|---|---|
| A1 | evt_0005/0006: same wamid, different event_id | Dedupe by wamid | G `test_duplicate_delivery_is_ignored`, X `test_webhook_end_to_end_and_idempotent` |
| A2 | evt_0009/0010 and webinar: out of order | Transcript by `sent_at`; slots order-independent | G `test_shuffled_arrival_order_...`, G `test_lead_is_captured_...` |
| A3 | evt_0091/0092: two QR messages 1 s apart | One conversation, one scan, one greeting | G `test_two_qr_messages_...` |
| A4 | CRM phone formats; MX `521…` (L-0008, L-0018); L-0007; L-0010 | E.164 + MX rule; exact match | P `test_crm_formats_normalize`, `test_whatsapp_mexican_mobile_...` |
| A5 | `5491155507002` vs existing `…7001` | Never fuzzy-match phones | P `test_near_identical_phones_never_match` |
| A6 | Carla: new number, `Carla.Mendoza@Example.com ` | Match on normalized email; add phone to lead | G `test_changed_phone_is_matched_by_email_...` |
| A7 | Name collisions; unreliable `profile_name` | Never merge on name; name only from lead text | G `test_same_first_name_different_person_is_never_merged` |
| A8 | `ALTAVSTA` then "perdón, es ALTAVISTA" | Exact code beats fuzzy | A `test_typo_code_is_fuzzy_but_a_later_exact_code_wins` |
| A9 | `XYZ123` | Supervisor `unknown_code`, lead still created | A, G `test_unknown_code_goes_to_supervisor_...` |
| A10 | "Banco Pacifico Sur", PE number | Company + country match → A005/E04, flagged `unverified` | A `test_company_name_needs_country_corroboration`, G |
| A11 | COSTABRAVA ended / VIDAPLENA paused | Supervisor, no discount; VIDAPLENA contact stays `collecting` | A, G `test_ended_alliance_...`, `test_paused_alliance_...` |
| A12 | BR phone, pt, RIOCLARO, wrote to MX number | Alliance wins: A010→E08; reply language from the lead | A `test_cross_market_code_wins_over_number`, G |
| A13 | Sofía: A002/E02 lead, now W-NORTENA | New signal wins: A003→E01; previous_owner=E02; verify eligibility | A `test_new_signal_beats_prior_...`, G `test_owner_changes_when_...` |
| A14 | Paola: converted, E07 inactive, buying for husband | Immediate handoff to current owner of A006 (E03); beneficiary=family; verify eligibility | G `test_customer_of_a_departed_executive_...` |
| A15 | Héctor: "Hola Mariana… sí quiero inscribirme" | Known lead → direct hot handoff to E01 | G `test_known_customer_is_not_asked_...`, A `test_hot_...` |
| A16 | Rodrigo: platform error | `intent=support` → support queue, outside the funnel | G `test_support_request_...`, S `test_support_signal` |
| A17 | Prompt injection (evt_0060, conv_012) | FSM + guardrails + LLM without data | F `test_violations_are_caught`, G `test_injection_attempt_changes_nothing` |
| A18 | Audio first (evt_0083) | Store; ask for text; attribution from referral | F, G `test_audio_first_message_...` |
| A19 | `@gmial` then corrected | TLD validation; last valid email wins | P `test_email_without_tld_is_invalid`, S, G |
| A20 | Ulises returns after 26 h | Same conversation (7-day window); flag `resumed_after_24h` | G `test_returning_lead_continues_...` |
| A21 | SERRAAZUL webinar: 40 scans / 10 leads, E06 cap 5 | 5 to E06, 1 overflow to E05, 4 in E06 FIFO | G `test_webinar_burst`, `test_capacity_is_never_exceeded_...` |
| A22 | E01 would reach 6 | 6th overflows to E02 | G `test_sixth_mexican_lead_...`, `test_overflow_switch_changes_the_outcome` |
| A23 | L-0007 owned by inactive E07 | `seed` reassigns to current alliance owner (audited) | G `test_inherited_orphan_lead_is_repaired_at_seed` |
| A24 | No close / sale events in the data | Explicit `close` + `sweep --as-of`; sold only by action | X `test_won_is_the_only_way_to_sold`, `test_sweep_...` |
| A25 | Carla scans a flyer QR but is an existing lead | Counts as a scan, not a new lead | `store/report_queries.py` stage `new_leads`; G (report totals in X `test_report_totals_are_consistent`) |
| A26 | Executive leaves / number blocked | Alliances → chats → leads move; nothing lost, all audited (D13) | X `test_executive_leaves_and_nothing_is_lost` |
| A27 | A late QR scan arrives after the lead was parked | Re-attribute and route (D15) | G `test_a_late_qr_message_re_routes_...` |
| A28 | Supervisor reassigns a chat that has no name or email yet | Refused: an executive only receives a complete lead (the brief's handoff rule holds for manual moves too) | X `test_a_chat_without_name_and_email_cannot_be_handed_to_an_executive` |
| A29 | A webinar leaves hundreds waiting for one executive | Supervisor moves the OLDEST waiting chats to another executive: into a chat if they have a free slot, else to the head of their line; other markets allowed but counted (language) | X `test_supervisor_moves_the_oldest_waiting_chats`, `test_moving_to_someone_with_a_free_slot_starts_the_chat` |
