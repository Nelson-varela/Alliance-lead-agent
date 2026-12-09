"""What the funnel costs and how fast the model answers.

Cost = model tokens + delivered business -> user WhatsApp messages (Meta service rate + BSP fee). Prices and
their sources live in config.py. Read-only; support conversations are outside the sales funnel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from leads_agent.config import Settings
from leads_agent.store.repo import Repo


@dataclass(frozen=True)
class ConversationCost:
    alliance_id: str | None
    source: str
    market: str
    outbound: int  # billed by Meta
    inbound: int  # free
    wa_usd: float
    llm_usd: float
    is_lead: bool

    @property
    def usd(self) -> float:
        return self.wa_usd + self.llm_usd


# ------------------------------------------------------------------- unit prices
def token_usd(settings: Settings, tokens_in: int, tokens_out: int) -> float:
    return (tokens_in * settings.llm_usd_per_1m_input + tokens_out * settings.llm_usd_per_1m_output) / 1e6


def message_usd(settings: Settings, market: str) -> float:
    return settings.wa_usd_per_service_message.get(market, 0.0) + settings.bsp_usd_per_message


def conversation_costs(repo: Repo, settings: Settings) -> list[ConversationCost]:
    out = []
    for c in repo.sales_conversations():
        counts = repo.message_count(c["conv_id"])
        outbound = counts.get("ai", 0) + counts.get("exec", 0)  # Meta bills only business -> user messages
        market = c["market"] or "LATAM"
        tokens = repo.conversation_tokens(c["conv_id"])
        out.append(ConversationCost(
            alliance_id=c["alliance_id"], source=c["source"] or "(none)", market=market,
            outbound=outbound, inbound=counts.get("lead", 0), wa_usd=outbound * message_usd(settings, market),
            llm_usd=token_usd(settings, tokens["ti"], tokens["tout"]), is_lead=c["ready_at"] is not None,
        ))
    return out


# --------------------------------------------------------------------- groupings
def _grouped(rows: list[ConversationCost], key) -> dict[str, list[ConversationCost]]:
    groups: dict[str, list[ConversationCost]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return groups


def _lead_totals(rows: list[ConversationCost]) -> dict[str, Any]:
    """Spend of a group and what each of its leads costs (scans that never became leads are included)."""
    usd, leads = sum((r.usd for r in rows), 0.0), sum(r.is_lead for r in rows)
    return {"usd": round(usd, 4), "conversations": len(rows), "leads": leads,
            "usd_per_lead": round(usd / leads, 4) if leads else None}


def by_alliance(rows: list[ConversationCost]) -> dict[str, dict[str, Any]]:
    return {
        name: {**_lead_totals(group),
               "model_usd": round(sum((r.llm_usd for r in group), 0.0), 4),
               "whatsapp_usd": round(sum((r.wa_usd for r in group), 0.0), 4)}
        for name, group in _grouped(rows, lambda r: r.alliance_id or "(unmatched)").items()
    }


def by_source(rows: list[ConversationCost]) -> dict[str, dict[str, Any]]:
    """Which QR works better: what a lead costs per source."""
    return {name: _lead_totals(group) for name, group in _grouped(rows, lambda r: r.source).items()}


def by_market(rows: list[ConversationCost], settings: Settings) -> dict[str, dict[str, Any]]:
    return {
        market: {"conversations": len(group), "outbound": sum(r.outbound for r in group),
                 "inbound": sum(r.inbound for r in group), "usd": round(sum((r.wa_usd for r in group), 0.0), 4),
                 "rate": message_usd(settings, market)}
        for market, group in _grouped(rows, lambda r: r.market).items()
    }


# ------------------------------------------------------------------------ report
def model_usage(repo: Repo, settings: Settings) -> dict[str, Any]:
    """Tokens and spend per task and per model, and how often the model (not a template) wrote the reply."""
    tasks, models, replies = repo.usage_by_task(), repo.usage_by_model(), repo.intake_reply_counts()

    def row(label: str, r: dict[str, Any]) -> dict[str, Any]:
        ti, tout = r["ti"] or 0, r["tout"] or 0
        return {label: r[label], "calls": r["calls"], "tokens_in": ti, "tokens_out": tout,
                "usd": round(token_usd(settings, ti, tout), 5)}

    return {
        "tokens_in": sum(r["ti"] or 0 for r in tasks),
        "tokens_out": sum(r["tout"] or 0 for r in tasks),
        "by_task": [row("task", r) for r in tasks],
        "by_model": [row("model", r) for r in models],
        "intake_replies": {"llm": replies["llm"] or 0, "template": replies["template"] or 0},
    }


def cost(repo: Repo, settings: Settings) -> dict[str, Any]:
    """The cost section of the report: model, WhatsApp and total; per conversation and per lead."""
    rows = conversation_costs(repo, settings)
    n, leads = len(rows), sum(r.is_lead for r in rows)
    model_usd, wa_usd = sum(r.llm_usd for r in rows), sum(r.wa_usd for r in rows)
    total = model_usd + wa_usd

    def per_conversation(x: float, digits: int) -> float | None:
        return round(x / n, digits) if n else None

    def per_lead(x: float, digits: int) -> float | None:
        return round(x / leads, digits) if leads else None

    return {
        "conversations": n,
        "leads": leads,
        "total_usd": round(total, 4),
        "usd_per_conversation": per_conversation(total, 5),
        "usd_per_lead": per_lead(total, 4),
        "model": {"usd": round(model_usd, 5), "per_conversation": per_conversation(model_usd, 6),
                  "per_lead": per_lead(model_usd, 5)},
        "whatsapp": {
            "usd": round(wa_usd, 4), "per_conversation": per_conversation(wa_usd, 5), "per_lead": per_lead(wa_usd, 4),
            "outbound_messages": sum(r.outbound for r in rows), "inbound_messages": sum(r.inbound for r in rows),
            "by_market": by_market(rows, settings), "rates": settings.wa_usd_per_service_message,
            "bsp_fee": settings.bsp_usd_per_message, "template_rates": settings.wa_usd_per_template,
        },
        "by_alliance": by_alliance(rows),
        "by_source": by_source(rows),
        "llm_mode": settings.llm_mode,
        "model_name": settings.llm_model,
        "fallback_models": list(settings.llm_fallback_models),
        "rates_per_1m": {"input": settings.llm_usd_per_1m_input, "output": settings.llm_usd_per_1m_output},
        **model_usage(repo, settings),
    }


# ----------------------------------------------------------------------- latency
def _percentile(xs: list[int], q: float) -> int | None:
    """Nearest-rank percentile (q in 0..1)."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def _latency_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = [r["latency_ms"] for r in rows]
    first_token = [r["ttft_ms"] for r in rows if r["ttft_ms"]]
    return {"calls": len(rows), "p50_ms": _percentile(total, .5), "p95_ms": _percentile(total, .95),
            "max_ms": max(total) if total else None, "ttft_p50_ms": _percentile(first_token, .5)}


def llm_latency(repo: Repo) -> dict[str, Any]:
    """Model answer time from `llm_calls.latency_ms` (real wall time of the call, only for live calls)."""
    rows = repo.timed_llm_calls()
    models = sorted({r["model"] for r in rows})
    return {"overall": _latency_stats(rows),
            "by_model": [{"model": m, **_latency_stats([r for r in rows if r["model"] == m])} for m in models]}
