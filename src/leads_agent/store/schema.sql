-- SQLite stand-in for the CRM. All SQL that touches these tables lives in repo.py.
-- Timestamps are ISO-8601 UTC strings (sortable as text). IDs are deterministic so a replay on a clean
-- database produces an identical canonical dump (DECISIONS D4).

CREATE TABLE IF NOT EXISTS alliances (
  alliance_id TEXT PRIMARY KEY, company_name TEXT, code TEXT, country TEXT, language TEXT, market TEXT,
  owner_exec_id TEXT, status TEXT, qr_webinar_ref TEXT, qr_diffusion_ref TEXT
);
CREATE TABLE IF NOT EXISTS executives (
  exec_id TEXT PRIMARY KEY, name TEXT, market TEXT, active INTEGER, max_concurrent_chats INTEGER, left_on TEXT
);
CREATE TABLE IF NOT EXISTS business_numbers (
  market TEXT PRIMARY KEY, whatsapp_number TEXT UNIQUE, default_language TEXT
);

CREATE TABLE IF NOT EXISTS leads (
  lead_id TEXT PRIMARY KEY,
  full_name TEXT, email TEXT,                 -- email stored normalized (lowercase, trimmed)
  alliance_id TEXT, owner_exec_id TEXT,
  status TEXT,                                -- new | contacted | converted | student
  created_on TEXT, last_inbound_at TEXT,
  origin TEXT NOT NULL                        -- historical (CRM before the events) | agent
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_leads_email ON leads(email) WHERE email IS NOT NULL;
CREATE TABLE IF NOT EXISTS lead_phones (
  phone TEXT PRIMARY KEY,                     -- normalized E.164 digits
  lead_id TEXT NOT NULL REFERENCES leads(lead_id)
);

-- Raw webhook deliveries. wa_message_id UNIQUE is the idempotency key (not event_id: redeliveries get new ones).
CREATE TABLE IF NOT EXISTS inbox_events (
  wa_message_id TEXT PRIMARY KEY, event_id TEXT, received_at TEXT, raw TEXT
);

CREATE TABLE IF NOT EXISTS conversations (
  conv_id TEXT PRIMARY KEY,
  wa_id TEXT NOT NULL, business_number TEXT, market TEXT, language TEXT,
  alliance_id TEXT, source TEXT, match_method TEXT, verified INTEGER DEFAULT 1, unknown_code TEXT,
  state TEXT NOT NULL,                        -- collecting | ready | handed_off | closed
  queue TEXT NOT NULL,                        -- ai_intake | exec | exec_waiting | supervisor | support | closed
  queue_reason TEXT,
  handler_exec_id TEXT, previous_owner_id TEXT,
  lead_id TEXT REFERENCES leads(lead_id),
  name TEXT, name_sent_at TEXT, email TEXT, email_sent_at TEXT, email_invalid_seen INTEGER DEFAULT 0,
  known_lead INTEGER DEFAULT 0, intent TEXT DEFAULT 'sales',
  flags TEXT DEFAULT '[]',                    -- JSON list: unverified_alliance, verify_eligibility, ...
  last_ai_action TEXT, last_ai_reply_at TEXT, last_lead_sent_at TEXT,
  first_inbound_at TEXT, first_reply_at TEXT, ready_at TEXT, handed_off_at TEXT, last_activity_at TEXT,
  closed_at TEXT, outcome TEXT                -- won | lost | expired | superseded
);
CREATE INDEX IF NOT EXISTS ix_conv_wa ON conversations(wa_id);
CREATE INDEX IF NOT EXISTS ix_conv_queue ON conversations(queue, handler_exec_id);

CREATE TABLE IF NOT EXISTS messages (
  wa_message_id TEXT PRIMARY KEY,             -- AI / exec messages get synthetic ids
  conv_id TEXT NOT NULL REFERENCES conversations(conv_id),
  role TEXT NOT NULL,                         -- lead | ai | exec
  kind TEXT, text TEXT, sent_at TEXT, referral_ref TEXT, meta TEXT
);
CREATE INDEX IF NOT EXISTS ix_msg_conv ON messages(conv_id, sent_at);

CREATE TABLE IF NOT EXISTS assignments (        -- audit trail of every ownership change
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  conv_id TEXT, lead_id TEXT, from_exec TEXT, to_exec TEXT, reason TEXT, at TEXT
);

CREATE TABLE IF NOT EXISTS llm_calls (          -- tokens per call -> cost per conversation (not part of the canonical dump)
  call_key TEXT PRIMARY KEY, conv_id TEXT, task TEXT, model TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cached INTEGER, fallback_reason TEXT,
  latency_ms INTEGER DEFAULT 0, ttft_ms INTEGER DEFAULT 0   -- wall time of the answering call / time to first token
);
CREATE TABLE IF NOT EXISTS extractions (
  conv_id TEXT PRIMARY KEY, payload TEXT, prompt_version TEXT, last_msg_at TEXT
);
