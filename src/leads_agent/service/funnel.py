"""Read-only reporting: funnel by alliance / executive / QR source, queues, loads and time.
Cost and model latency are in costing.py; the SQL is in store/report_queries.py.

Stage definitions (DECISIONS D9). Support conversations are outside the sales funnel.
  scanned    one per conversation (not per message)
  leads      conversation reached name + email (an existing lead returning counts: it is a qualified chat)
  new_leads  of those, the ones the agent CREATED (an existing lead who scans again is a scan, not a new lead: A25)
  handed_off with an executive now
  waiting    owned, queued in the executive's FIFO
  sold       closed with outcome 'won' (only an explicit action sets it)
"""

from __future__ import annotations

from statistics import median
from typing import Any

from leads_agent.config import Settings
from leads_agent.core.timeutil import gap_seconds
from leads_agent.service.costing import cost, llm_latency
from leads_agent.store.repo import Repo
from leads_agent.store.report_queries import FUNNEL_GROUPS


def funnel(repo: Repo, group_by: str = "alliance") -> list[dict[str, Any]]:
    if group_by not in FUNNEL_GROUPS:
        raise ValueError(f"group_by must be one of {sorted(FUNNEL_GROUPS)}")
    return [{k: (v or 0) if k != "grp" else v for k, v in r.items()} for r in repo.funnel_rows(group_by)]


def totals(repo: Repo) -> dict[str, int]:
    return {k: (v or 0) for k, v in repo.funnel_totals().items()}


def queues(repo: Repo) -> dict[str, Any]:
    loads, waiting, oldest = repo.exec_loads(), repo.waiting_by_executive(), repo.oldest_waiting_by_executive()
    return {
        "executives": [
            {"exec_id": e.exec_id, "name": e.name, "market": e.market, "active": e.active,
             "open_chats": loads.get(e.exec_id, 0), "max": e.max_concurrent_chats,
             "waiting": waiting.get(e.exec_id, 0), "oldest_waiting_at": oldest.get(e.exec_id)}
            for e in repo.executives().values()
        ],
        "supervisor": repo.supervisor_queue(),
        "support": repo.support_queue(),
        "intake_in_progress": repo.intake_in_progress(),
        "unowned": repo.unowned_count(),  # D6 invariant: must always be 0
    }


def _duration_stats(xs: list[float]) -> dict[str, Any]:
    return {"n": len(xs), "median_s": round(median(xs), 1) if xs else None,
            "max_s": round(max(xs), 1) if xs else None}


def timings(repo: Repo) -> dict[str, Any]:
    first, to_exec = [], []
    for c in repo.sales_conversations():
        if c["first_reply_at"]:
            first.append(gap_seconds(c["first_reply_at"], c["first_inbound_at"]))
        if c["handed_off_at"]:
            to_exec.append(gap_seconds(c["handed_off_at"], c["first_inbound_at"]))
    return {
        "first_reply": _duration_stats(first),  # replay is simulated time: real p95 comes from live webhook logs
        "time_to_executive": _duration_stats(to_exec),
    }


def build_report(repo: Repo, settings: Settings) -> dict[str, Any]:
    return {
        "totals": totals(repo),
        "by_alliance": funnel(repo, "alliance"),
        "by_executive": funnel(repo, "executive"),
        "by_handler": funnel(repo, "handler"),
        "by_source": funnel(repo, "source"),
        "by_alliance_executive": funnel(repo, "alliance_executive"),
        "queues": queues(repo),
        "timings": timings(repo),
        "cost": cost(repo, settings),
        "llm_latency": llm_latency(repo),
        "historical_crm": repo.historical_lead_statuses(),
    }


def render_text(r: dict[str, Any]) -> str:
    def table(rows: list[dict], key: str = "grp") -> list[str]:
        head = f"{'':<22}{'scanned':>8}{'leads':>7}{'new':>5}{'handed':>8}{'waiting':>8}{'sold':>6}"
        lines = [head]
        for x in rows:
            lines.append(f"{x[key]!s:<22}{x['scanned']:>8}{x['leads']:>7}{x['new_leads']:>5}"
                         f"{x['handed_off']:>8}{x['waiting']:>8}{x['sold']:>6}")
        return lines

    t, q, c = r["totals"], r["queues"], r["cost"]
    out = ["== FUNNEL (total) ==", *table([{"grp": "ALL", **t}]),
           "", "== BY ALLIANCE ==", *table(r["by_alliance"]),
           "", "== BY EXECUTIVE (alliance owner) ==", *table(r["by_executive"]),
           "", "== BY HANDLER (who holds the chat now) ==", *table(r["by_handler"]),
           "", "== BY QR SOURCE (webinar vs flyer) ==", *table(r["by_source"]),
           "", "== EXECUTIVES (open chats / max, waiting) =="]
    out += [f"  {e['exec_id']} {e['name']:<18} {e['open_chats']}/{e['max']}  waiting={e['waiting']}"
            f"{'' if e['active'] else '  (inactive)'}" for e in q["executives"]]
    out += ["", f"== SUPERVISOR QUEUE ({len(q['supervisor'])}) =="]
    out += [f"  {s['conv_id']} {s['reason']:<16} alliance={s['alliance_id']} {s['name'] or '-'} {s['email'] or '-'}"
            for s in q["supervisor"]]
    out += [f"== SUPPORT ({len(q['support'])}) ==", f"== INTAKE IN PROGRESS: {q['intake_in_progress']}",
            f"== UNOWNED (must be 0): {q['unowned']}"]
    tm = r["timings"]
    out += ["", f"first reply: {tm['first_reply']}  time to executive: {tm['time_to_executive']}",
            f"cost: ${c['total_usd']} over {c['conversations']} conversations / {c['leads']} leads "
            f"=> ${c['usd_per_conversation']}/conversation, ${c['usd_per_lead']}/lead "
            f"(model ${c['model']['usd']} + WhatsApp ${c['whatsapp']['usd']}; {c['model_name']}, llm_mode={c['llm_mode']})"]
    return "\n".join(out)
