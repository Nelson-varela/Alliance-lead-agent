"""Read-only queries behind the supervisor reports. `Repo` inherits them, so callers see one object.

Together with repo.py this is the only place with SQL: moving to another store means rewriting `store/`.
"""

from __future__ import annotations

from typing import Any

Row = dict[str, Any]

# What the funnel can be grouped by -> the SQL expression that names the group.
FUNNEL_GROUPS = {
    "alliance": "COALESCE(c.alliance_id, '(unmatched)')",
    # executive = the alliance OWNER: scans exist before anyone handles the chat, so they belong to the owner.
    "executive": "COALESCE(a.owner_exec_id, '(unmatched)')",
    # handler = who actually holds the chat now (differs from the owner on overflow / reassignment)
    "handler": "COALESCE(c.handler_exec_id, '(none)')",
    "source": "COALESCE(c.source, '(none)')",
    "alliance_executive": "COALESCE(c.alliance_id, '(unmatched)') || ' / ' || COALESCE(c.handler_exec_id, '(none)')",
}

# Funnel stage definitions (DECISIONS D9).
_STAGES = """
  COUNT(*) AS scanned,
  SUM(c.ready_at IS NOT NULL) AS leads,
  SUM(l.origin = 'agent' AND c.known_lead = 0 AND c.conv_id = (
        SELECT MIN(conv_id) FROM conversations WHERE lead_id = c.lead_id)) AS new_leads,
  SUM(c.handed_off_at IS NOT NULL) AS handed_off,
  SUM(c.queue = 'exec_waiting') AS waiting,
  SUM(c.outcome = 'won') AS sold
"""


class ReportQueries:
    def _all(self, sql: str, params: tuple | list = ()) -> list[Row]:  # provided by Repo
        raise NotImplementedError

    # ------------------------------------------------------------------- funnel
    def funnel_rows(self, group_by: str) -> list[Row]:
        """One row per group. `group_by` must be a key of FUNNEL_GROUPS (the only value put into the SQL)."""
        return self._all(
            f"SELECT {FUNNEL_GROUPS[group_by]} AS grp, {_STAGES} FROM conversations c "
            "LEFT JOIN leads l ON l.lead_id = c.lead_id LEFT JOIN alliances a ON a.alliance_id = c.alliance_id "
            "WHERE c.queue != 'support' AND c.outcome IS NOT 'superseded' "
            "GROUP BY grp ORDER BY grp"
        )

    def funnel_totals(self) -> Row:
        return self._all(
            f"SELECT {_STAGES} FROM conversations c LEFT JOIN leads l ON l.lead_id = c.lead_id "
            "WHERE c.queue != 'support'")[0]

    def sales_conversations(self) -> list[Row]:
        """Every conversation in the sales funnel (support is outside it)."""
        return self._all("SELECT * FROM conversations WHERE queue != 'support' ORDER BY conv_id")

    def historical_lead_statuses(self) -> list[Row]:
        return self._all("SELECT status, COUNT(*) n FROM leads WHERE origin='historical' GROUP BY status ORDER BY status")

    # ------------------------------------------------------------------- queues
    def waiting_by_executive(self) -> dict[str, int]:
        rows = self._all("SELECT handler_exec_id, COUNT(*) n FROM conversations WHERE queue='exec_waiting' GROUP BY 1")
        return {r["handler_exec_id"]: r["n"] for r in rows}

    def oldest_waiting_by_executive(self) -> dict[str, str]:
        rows = self._all("SELECT handler_exec_id, MIN(ready_at) t FROM conversations WHERE queue='exec_waiting' GROUP BY 1")
        return {r["handler_exec_id"]: r["t"] for r in rows}

    def supervisor_queue(self) -> list[Row]:
        return self._all(
            "SELECT c.conv_id, c.queue_reason AS reason, c.alliance_id, c.name, c.email, c.wa_id, c.flags "
            "FROM conversations c WHERE c.queue = 'supervisor' ORDER BY c.conv_id")

    def support_queue(self) -> list[Row]:
        return self._all("SELECT conv_id, name, email, wa_id FROM conversations WHERE queue='support'")

    def intake_in_progress(self) -> int:
        return self._all("SELECT COUNT(*) n FROM conversations WHERE queue='ai_intake'")[0]["n"]

    def leads_overview(self) -> list[Row]:
        """Every lead with who owns it and where its latest conversation is. Newest agent leads first."""
        latest = "(SELECT c.{col} FROM conversations c WHERE c.lead_id = l.lead_id ORDER BY c.conv_id DESC LIMIT 1)"
        return self._all(
            "SELECT l.lead_id, l.full_name, l.email, l.alliance_id, a.company_name, l.owner_exec_id, "
            "e.name AS owner_name, e.active AS owner_active, l.status, l.origin, l.created_on, l.last_inbound_at, "
            "(SELECT group_concat(p.phone, ', ') FROM lead_phones p WHERE p.lead_id = l.lead_id) AS phones, "
            "(SELECT COUNT(*) FROM conversations c WHERE c.lead_id = l.lead_id) AS conversations, "
            f"{latest.format(col='conv_id')} AS last_conv, {latest.format(col='queue')} AS last_queue, "
            f"{latest.format(col='outcome')} AS last_outcome "
            "FROM leads l LEFT JOIN alliances a ON a.alliance_id = l.alliance_id "
            "LEFT JOIN executives e ON e.exec_id = l.owner_exec_id "
            "ORDER BY l.origin = 'agent' DESC, l.lead_id DESC"
        )

    def unowned_count(self) -> int:
        """D6 invariant: conversations parked with nobody accountable. Must always be 0."""
        return self._all(
            "SELECT COUNT(*) n FROM conversations c LEFT JOIN executives e ON e.exec_id = c.handler_exec_id "
            "WHERE c.queue IN ('exec','exec_waiting') AND (e.exec_id IS NULL OR e.active = 0)")[0]["n"]

    # ---------------------------------------------------------------- LLM usage
    def conversation_tokens(self, conv_id: str) -> Row:
        return self._all("SELECT COALESCE(SUM(tokens_in),0) ti, COALESCE(SUM(tokens_out),0) tout "
                         "FROM llm_calls WHERE conv_id = ?", (conv_id,))[0]

    def usage_by_model(self) -> list[Row]:
        return self._all("SELECT model, COUNT(*) calls, SUM(tokens_in) ti, SUM(tokens_out) tout FROM llm_calls "
                         "WHERE model != 'none' GROUP BY model ORDER BY calls DESC")

    def usage_by_task(self) -> list[Row]:
        return self._all("SELECT task, COUNT(*) calls, COALESCE(SUM(tokens_in),0) ti, "
                         "COALESCE(SUM(tokens_out),0) tout FROM llm_calls GROUP BY task")

    def intake_reply_counts(self) -> Row:
        """How many intake replies the model wrote vs how many fell back to a template."""
        return self._all("SELECT SUM(fallback_reason IS NULL) llm, SUM(fallback_reason IS NOT NULL) template "
                         "FROM llm_calls WHERE task = 'intake'")[0]

    def timed_llm_calls(self) -> list[Row]:
        return self._all("SELECT model, latency_ms, ttft_ms FROM llm_calls WHERE latency_ms > 0 AND model != 'none'")
