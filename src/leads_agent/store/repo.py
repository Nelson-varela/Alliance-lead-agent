"""Storage: writes and lookups (report queries are in report_queries.py). All SQL lives in `store/`;
swap this package to move from SQLite to Postgres or a Salesforce API."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any

from leads_agent.core.emails import normalize_email
from leads_agent.core.models import Alliance, Executive
from leads_agent.core.phones import normalize_phone
from leads_agent.store.report_queries import ReportQueries

SCHEMA = (Path(__file__).parent / "schema.sql").read_text("utf-8")
Row = dict[str, Any]


class Repo(ReportQueries):
    def __init__(self, path: str | Path = ":memory:"):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":  # one fsync per write capped a webinar burst at ~7 events/s
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(llm_calls)")}
        for col in ("latency_ms", "ttft_ms"):  # databases created before latency tracking
            if col not in cols:
                self.db.execute(f"ALTER TABLE llm_calls ADD COLUMN {col} INTEGER DEFAULT 0")

    # ------------------------------------------------------------------ helpers
    def _all(self, sql: str, params: tuple | list = ()) -> list[Row]:
        return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def _one(self, sql: str, params: tuple | list = ()) -> Row | None:
        r = self.db.execute(sql, params).fetchone()
        return dict(r) if r else None

    def _next_id(self, table: str, prefix: str, width: int = 4) -> str:
        n = self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        return f"{prefix}{n + 1:0{width}d}"

    # ------------------------------------------------------------- reference data
    def alliances(self) -> list[Alliance]:
        return [Alliance(**r) for r in self._all("SELECT * FROM alliances ORDER BY alliance_id")]

    def executives(self) -> dict[str, Executive]:
        return {
            r["exec_id"]: Executive(r["exec_id"], r["name"], r["market"], bool(r["active"]), r["max_concurrent_chats"])
            for r in self._all("SELECT * FROM executives ORDER BY exec_id")
        }

    # children first, so the foreign keys never block a delete
    ALL_TABLES = ("extractions", "llm_calls", "assignments", "messages", "conversations", "inbox_events",
                   "lead_phones", "leads", "business_numbers", "executives", "alliances")

    def wipe(self) -> None:
        """Delete every row (the server keeps the file open, so the file itself cannot be deleted).
        Call `seed` afterwards to get back to a freshly installed CRM."""
        for table in self.ALL_TABLES:
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("DELETE FROM sqlite_sequence")
        self.db.commit()

    def business_numbers(self) -> list[Row]:
        return self._all("SELECT * FROM business_numbers ORDER BY market")

    def alliance_rows(self) -> list[Row]:
        return self._all("SELECT * FROM alliances ORDER BY alliance_id")

    def executive_rows(self) -> list[Row]:
        return self._all("SELECT * FROM executives ORDER BY exec_id")

    def leads_owned_by(self, exec_id: str) -> list[Row]:
        return self._all("SELECT * FROM leads WHERE owner_exec_id = ?", (exec_id,))

    def business_number(self, number: str) -> Row | None:
        return self._one("SELECT * FROM business_numbers WHERE whatsapp_number = ?", (number,))

    def set_executive_active(self, exec_id: str, active: bool, left_on: str | None = None) -> None:
        self.db.execute(
            "UPDATE executives SET active = ?, left_on = ? WHERE exec_id = ?", (int(active), left_on, exec_id)
        )
        self.db.commit()

    def set_alliance_owner(self, alliance_id: str, exec_id: str) -> None:
        self.db.execute("UPDATE alliances SET owner_exec_id = ? WHERE alliance_id = ?", (exec_id, alliance_id))
        self.db.commit()

    # ------------------------------------------------------------------ leads
    def lead_by_phone(self, phone: str | None) -> Row | None:
        if not phone:
            return None
        return self._one(
            "SELECT l.* FROM leads l JOIN lead_phones p ON p.lead_id = l.lead_id WHERE p.phone = ?", (phone,)
        )

    def lead_by_email(self, email: str | None) -> Row | None:
        email = normalize_email(email)
        return self._one("SELECT * FROM leads WHERE email = ?", (email,)) if email else None

    def get_lead(self, lead_id: str) -> Row | None:
        return self._one("SELECT * FROM leads WHERE lead_id = ?", (lead_id,))

    def create_lead(self, *, full_name: str, email: str, alliance_id: str | None, owner_exec_id: str | None,
                    phone: str | None, at: str) -> str:
        lead_id = self._next_id("leads WHERE origin = 'agent'", "L-N")
        self.db.execute(
            "INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?)",
            (lead_id, full_name, normalize_email(email), alliance_id, owner_exec_id, "new", at[:10], at, "agent"),
        )
        if phone:
            self.add_lead_phone(lead_id, phone)
        self.db.commit()
        return lead_id

    def add_lead_phone(self, lead_id: str, phone: str) -> bool:
        """Attach a phone to a lead. Never steals a phone that already belongs to another lead."""
        cur = self.db.execute("INSERT OR IGNORE INTO lead_phones VALUES (?, ?)", (phone, lead_id))
        self.db.commit()
        return cur.rowcount == 1

    def update_lead(self, lead_id: str, **fields: Any) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE leads SET {cols} WHERE lead_id = ?", (*fields.values(), lead_id))
        self.db.commit()

    # --------------------------------------------------------------------- inbox
    def insert_inbox(self, event: Row) -> bool:
        """True if new, False if this wa_message_id was already received (duplicate delivery)."""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO inbox_events VALUES (?,?,?,?)",
            (event["wa_message_id"], event.get("event_id"), event.get("received_at"),
             json.dumps(event, ensure_ascii=False, sort_keys=True)),
        )
        self.db.commit()
        return cur.rowcount == 1

    # ------------------------------------------------------------- conversations
    def open_conversation(self, wa_id: str) -> Row | None:
        return self._one(
            "SELECT * FROM conversations WHERE wa_id = ? AND state != 'closed' ORDER BY conv_id DESC LIMIT 1",
            (wa_id,),
        )

    def get_conversation(self, conv_id: str) -> Row | None:
        return self._one("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,))

    def create_conversation(self, **fields: Any) -> str:
        conv_id = self._next_id("conversations", "C-")
        fields["conv_id"] = conv_id
        cols = ", ".join(fields)
        self.db.execute(f"INSERT INTO conversations ({cols}) VALUES ({', '.join('?' * len(fields))})",
                        list(fields.values()))
        self.db.commit()
        return conv_id

    def update_conversation(self, conv_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE conversations SET {cols} WHERE conv_id = ?", (*fields.values(), conv_id))
        self.db.commit()

    def list_conversations(self, queue: str | None = None) -> list[Row]:
        return self.conversations("queue = ?", (queue,)) if queue else self.conversations()

    def collecting_conversations(self) -> list[Row]:
        return self.conversations("state = 'collecting'")

    def open_chats_of(self, exec_id: str) -> list[Row]:
        return self.conversations("handler_exec_id = ? AND queue IN ('exec','exec_waiting')", (exec_id,))

    def conversations(self, where: str = "1=1", params: tuple | list = ()) -> list[Row]:
        """Takes a SQL fragment: for `store/` and tests only. Services use the named methods."""
        return self._all(f"SELECT * FROM conversations WHERE {where} ORDER BY conv_id", params)

    def conversations_of_contacts(self, wa_ids: list[str]) -> list[Row]:
        if not wa_ids:
            return []
        marks = ",".join("?" * len(wa_ids))
        return self._all(f"SELECT * FROM conversations WHERE wa_id IN ({marks}) ORDER BY conv_id", wa_ids)

    def exec_loads(self) -> dict[str, int]:
        """Open chats each executive holds right now. Historical CRM leads do not count (D5)."""
        rows = self._all(
            "SELECT handler_exec_id, COUNT(*) AS n FROM conversations "
            "WHERE queue = 'exec' AND state != 'closed' AND handler_exec_id IS NOT NULL GROUP BY handler_exec_id"
        )
        return {r["handler_exec_id"]: r["n"] for r in rows}

    def waiting_of(self, exec_id: str, limit: int) -> list[Row]:
        """One executive's waiting chats, oldest first."""
        return self._all("SELECT * FROM conversations WHERE queue = 'exec_waiting' AND handler_exec_id = ? "
                         "ORDER BY ready_at, conv_id LIMIT ?", (exec_id, limit))

    def waiting_for(self, market: str) -> list[Row]:
        """exec_waiting conversations of a market, oldest first (the FIFO)."""
        return self._all(
            "SELECT c.* FROM conversations c JOIN alliances a ON a.alliance_id = c.alliance_id "
            "WHERE c.queue = 'exec_waiting' AND a.market = ? ORDER BY c.ready_at, c.conv_id", (market,)
        )

    # ------------------------------------------------------------------ messages
    def add_message(self, *, wa_message_id: str, conv_id: str, role: str, kind: str, text: str,
                    sent_at: str, referral_ref: str | None = None, meta: str | None = None) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO messages VALUES (?,?,?,?,?,?,?,?)",
            (wa_message_id, conv_id, role, kind, text, sent_at, referral_ref, meta),
        )
        self.db.commit()
        return cur.rowcount == 1

    def messages(self, conv_id: str, role: str | None = None) -> list[Row]:
        sql = "SELECT * FROM messages WHERE conv_id = ?" + (" AND role = ?" if role else "")
        # same timestamp: the lead's message first, then the AI's reply, then the executive's
        sql += " ORDER BY sent_at, CASE role WHEN 'lead' THEN 0 WHEN 'ai' THEN 1 ELSE 2 END, wa_message_id"
        return self._all(sql, (conv_id, role) if role else (conv_id,))

    def message_count(self, conv_id: str) -> dict[str, int]:
        rows = self._all("SELECT role, COUNT(*) AS n FROM messages WHERE conv_id = ? GROUP BY role", (conv_id,))
        return {r["role"]: r["n"] for r in rows}

    # --------------------------------------------------------------- audit / cost
    def add_assignment(self, *, conv_id: str | None, lead_id: str | None, from_exec: str | None,
                       to_exec: str | None, reason: str, at: str) -> None:
        self.db.execute(
            "INSERT INTO assignments (conv_id, lead_id, from_exec, to_exec, reason, at) VALUES (?,?,?,?,?,?)",
            (conv_id, lead_id, from_exec, to_exec, reason, at),
        )
        self.db.commit()

    def record_llm_call(self, *, call_key: str, conv_id: str | None, task: str, model: str,
                        tokens_in: int, tokens_out: int, cached: bool, fallback_reason: str | None,
                        latency_ms: int = 0, ttft_ms: int = 0) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO llm_calls (call_key, conv_id, task, model, tokens_in, tokens_out, cached, "
            "fallback_reason, latency_ms, ttft_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (call_key, conv_id, task, model, tokens_in, tokens_out, int(cached), fallback_reason, latency_ms, ttft_ms),
        )
        self.db.commit()

    def save_extraction(self, conv_id: str, payload: dict, prompt_version: str, last_msg_at: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO extractions VALUES (?,?,?,?)",
            (conv_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), prompt_version, last_msg_at),
        )
        self.db.commit()

    def get_extraction(self, conv_id: str) -> dict | None:
        row = self._one("SELECT payload, prompt_version FROM extractions WHERE conv_id = ?", (conv_id,))
        return {**json.loads(row["payload"]), "prompt_version": row["prompt_version"]} if row else None

    # ------------------------------------------------------------------ queries
    def canonical_dump(self) -> dict[str, list[Row]]:
        """Business state only: stable IDs, no processing noise. Replay twice must give an equal dump (D4)."""
        q = {
            "leads": "SELECT * FROM leads ORDER BY lead_id",
            "lead_phones": "SELECT * FROM lead_phones ORDER BY phone",
            "conversations": "SELECT * FROM conversations ORDER BY conv_id",
            "messages": "SELECT * FROM messages ORDER BY wa_message_id",
            "assignments": "SELECT conv_id, lead_id, from_exec, to_exec, reason, at FROM assignments "
                           "ORDER BY at, conv_id, lead_id, to_exec, reason",
            "extractions": "SELECT * FROM extractions ORDER BY conv_id",
        }
        return {name: self._all(sql) for name, sql in q.items()}

    def sql(self, sql: str, params: tuple | list = ()) -> list[Row]:
        """Read-only escape hatch for tests and debugging. Application code does not use it."""
        return self._all(sql, params)

    def commit(self) -> None:
        self.db.commit()

    def close(self) -> None:
        self.db.close()


# ----------------------------------------------------------------------- seeding
def _read(path: Path) -> list[Row]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def seed(repo: Repo, data_dir: Path) -> dict[str, int]:
    """Load the reference data and the pre-existing CRM leads. Idempotent (INSERT OR IGNORE)."""
    db = repo.db
    for r in _read(data_dir / "alliances.csv"):
        db.execute("INSERT OR IGNORE INTO alliances VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(
            r[k] for k in ("alliance_id", "company_name", "code", "country", "language", "market",
                           "owner_exec_id", "status", "qr_webinar_ref", "qr_diffusion_ref")))
    for r in _read(data_dir / "executives.csv"):
        db.execute("INSERT OR IGNORE INTO executives VALUES (?,?,?,?,?,?)", (
            r["exec_id"], r["name"], r["market"], int(r["active"] == "true"),
            int(r["max_concurrent_chats"]), r["left_on"] or None))
    for r in _read(data_dir / "business_numbers.csv"):
        db.execute("INSERT OR IGNORE INTO business_numbers VALUES (?,?,?)",
                   (r["market"], r["whatsapp_number"], r["default_language"]))
    for r in _read(data_dir / "existing_leads.csv"):
        db.execute("INSERT OR IGNORE INTO leads VALUES (?,?,?,?,?,?,?,?,?)", (
            r["lead_id"], r["full_name"], normalize_email(r["email"]), r["alliance_id"], r["owner_exec_id"],
            r["status"], r["created_on"], r["last_inbound_at"], "historical"))
        phone = normalize_phone(r["phone"])
        if phone:
            db.execute("INSERT OR IGNORE INTO lead_phones VALUES (?, ?)", (phone, r["lead_id"]))
    db.commit()
    repaired = _repair_orphaned_leads(repo)
    return {
        "alliances": len(repo.alliances()),
        "executives": len(repo.executives()),
        "leads": repo.db.execute("SELECT COUNT(*) FROM leads").fetchone()[0],
        "owner_repaired": repaired,
    }


def _repair_orphaned_leads(repo: Repo) -> int:
    """A23: 'zero leads without an owner' also covers the CRM we inherit. A lead owned by someone who left
    (L-0007, owner E07) moves to the current owner of its alliance, with an audit row."""
    execs = repo.executives()
    alliances = {a.alliance_id: a for a in repo.alliances()}
    n = 0
    for lead in repo.sql("SELECT * FROM leads WHERE owner_exec_id IS NOT NULL ORDER BY lead_id"):
        owner = execs.get(lead["owner_exec_id"])
        alliance = alliances.get(lead["alliance_id"])
        if owner and not owner.active and alliance and execs[alliance.owner_exec_id].active:
            repo.update_lead(lead["lead_id"], owner_exec_id=alliance.owner_exec_id)
            repo.add_assignment(conv_id=None, lead_id=lead["lead_id"], from_exec=owner.exec_id,
                                to_exec=alliance.owner_exec_id, reason="owner_left_company",
                                at="seed")
            n += 1
    return n
