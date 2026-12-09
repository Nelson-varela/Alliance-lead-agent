"""Things people do AFTER a conversation exists: close it, reassign it, send as executive, sweep.

Each is a small function over `repo` + the pure `choose_handler`, so a changed rule
(round-robin, different overflow, leaver policy) is a local edit. `now` is always an argument."""

from __future__ import annotations

import json
from typing import Any

from leads_agent.core.routing import choose_handler
from leads_agent.core.timeutil import gap_seconds
from leads_agent.llm.client import LLMError
from leads_agent.llm.extractor import PROMPT_VERSION as EXTRACTION_PROMPT
from leads_agent.llm.extractor import extract
from leads_agent.service.process_event import Ctx
from leads_agent.store.repo import Row

OUTCOMES = {"won", "lost"}


class ActionError(ValueError):
    pass


def _conv(ctx: Ctx, conv_id: str) -> Row:
    conv = ctx.repo.get_conversation(conv_id)
    if not conv:
        raise ActionError(f"unknown conversation {conv_id}")
    return conv


def close_conversation(ctx: Ctx, conv_id: str, outcome: str, now: str) -> Row:
    """Executive / supervisor closes a chat. 'won' is the ONLY way a lead becomes 'sold' (A24)."""
    if outcome not in OUTCOMES:
        raise ActionError(f"outcome must be one of {sorted(OUTCOMES)}")
    repo = ctx.repo
    conv = _conv(ctx, conv_id)
    if conv["state"] == "closed":
        return conv
    repo.update_conversation(conv_id, state="closed", queue="closed", closed_at=now, outcome=outcome)
    if outcome == "won" and conv["lead_id"]:
        repo.update_lead(conv["lead_id"], status="converted")
    if conv["handler_exec_id"] and conv["queue"] == "exec":
        promote_waiting(ctx, conv["handler_exec_id"], now)  # the freed slot goes to the FIFO head
    return repo.get_conversation(conv_id)  # type: ignore[return-value]


_EXTRACTION_ROLES = {"lead": "lead", "ai": "ai_agent", "exec": "executive"}  # same names the eval set uses


async def extract_conversation(ctx: Ctx, conv_id: str) -> dict[str, Any] | None:
    """After a conversation ends: extract the 5 fields (+ purchased) from its transcript and store them.

    Returns None (nothing stored) when there is nothing to read or the LLM is unavailable (fake mode, outage):
    closing a chat must never fail because the extraction could not run; it can be re-run later."""
    repo = ctx.repo
    conv = _conv(ctx, conv_id)
    msgs = [m for m in repo.messages(conv_id) if m["text"] and m["role"] in _EXTRACTION_ROLES]
    if not any(m["role"] == "lead" for m in msgs):
        return None
    alliance = next((a for a in repo.alliances() if a.alliance_id == conv["alliance_id"]), None)
    turns = [{"role": _EXTRACTION_ROLES[m["role"]], "text": m["text"]} for m in msgs]
    try:
        ex = await extract(ctx.llm, turns, alliance_country=alliance.country if alliance else None,
                           language=conv["language"], conversation_key=conv_id)
    except LLMError:
        return None
    payload = {**ex.as_dict(), "warnings": ex.warnings, "tokens_in": ex.tokens_in, "tokens_out": ex.tokens_out}
    repo.save_extraction(conv_id, payload, EXTRACTION_PROMPT, msgs[-1]["sent_at"])
    return payload


def promote_waiting(ctx: Ctx, exec_id: str, now: str) -> Row | None:
    """Give the executive the oldest waiting chat they may take (own alliances first, then overflow)."""
    repo = ctx.repo
    ex = repo.executives().get(exec_id)
    if not ex or not ex.active or repo.exec_loads().get(exec_id, 0) >= ex.max_concurrent_chats:
        return None
    alliances = {a.alliance_id: a for a in repo.alliances()}
    waiting = repo.waiting_for(ex.market)
    own = [c for c in waiting if alliances[c["alliance_id"]].owner_exec_id == exec_id]
    pool = own or (waiting if ctx.settings.overflow_enabled else [])
    if not pool:
        return None
    conv = pool[0]
    _assign(ctx, conv, exec_id, "exec", "promoted_from_waiting", now)
    return repo.get_conversation(conv["conv_id"])


def reassign(ctx: Ctx, conv_id: str, to_exec_id: str, now: str, reason: str = "supervisor_reassign") -> Row:
    """Supervisor moves a conversation (and its lead) to another active executive. History stays with
    the company: the transcript is never touched, only ownership + an audit row."""
    ex = ctx.repo.executives().get(to_exec_id)
    if not ex or not ex.active:
        raise ActionError(f"{to_exec_id} is not an active executive")
    conv = _conv(ctx, conv_id)
    if conv["state"] == "closed":
        raise ActionError("conversation is closed")
    if not conv["lead_id"]:  # handoff rule: an executive only receives a lead that has a name and an email
        raise ActionError("this conversation has no lead yet (name and email missing): it cannot go to an executive")
    full = ctx.repo.exec_loads().get(to_exec_id, 0) >= ex.max_concurrent_chats
    _assign(ctx, conv, to_exec_id, "exec_waiting" if full else "exec", reason, now)
    return ctx.repo.get_conversation(conv_id)  # type: ignore[return-value]


def move_waiting(ctx: Ctx, from_exec: str, to_exec: str, count: int, now: str) -> dict[str, int]:
    """Supervisor moves the `count` OLDEST chats waiting for one executive to another. Each one goes straight
    into a chat if the target has a free slot, otherwise to the head of the target's waiting line. Moving to
    another market is allowed (the supervisor decides) but counted: the lead may speak another language."""
    if from_exec == to_exec:
        raise ActionError("pick a different executive")
    target = ctx.repo.executives().get(to_exec)
    if not target or not target.active:
        raise ActionError(f"{to_exec} is not an active executive")
    if count < 1:
        raise ActionError("move at least one chat")
    markets = {a.alliance_id: a.market for a in ctx.repo.alliances()}
    result = {"moved": 0, "now_chatting": 0, "waiting_for_target": 0, "other_market": 0}
    for conv in ctx.repo.waiting_of(from_exec, count):
        after = reassign(ctx, conv["conv_id"], to_exec, now, reason="supervisor_bulk_move")
        result["moved"] += 1
        result["now_chatting" if after["queue"] == "exec" else "waiting_for_target"] += 1
        result["other_market"] += markets.get(conv["alliance_id"]) != target.market
    return result


def _assign(ctx: Ctx, conv: Row, exec_id: str, queue: str, reason: str, now: str) -> None:
    repo = ctx.repo
    with_exec = queue == "exec"
    repo.update_conversation(
        conv["conv_id"], queue=queue, queue_reason=reason, handler_exec_id=exec_id,
        previous_owner_id=conv["handler_exec_id"] or conv["previous_owner_id"],
        state="handed_off" if with_exec else "ready",
        handed_off_at=conv["handed_off_at"] or now if with_exec else conv["handed_off_at"],
        ready_at=conv["ready_at"] or now,
    )
    if conv["lead_id"]:
        repo.update_lead(conv["lead_id"], owner_exec_id=exec_id)
    repo.add_assignment(conv_id=conv["conv_id"], lead_id=conv["lead_id"], from_exec=conv["handler_exec_id"],
                        to_exec=exec_id, reason=f"{queue}:{reason}", at=now)


def deactivate_executive(ctx: Ctx, exec_id: str, left_on: str, now: str) -> dict[str, int]:
    """An executive leaves or is blocked (the brief's core pain). In this order:
    1. their ALLIANCES move to the least-loaded active colleague of the same market (otherwise new leads
       would keep landing on the person who left),
    2. their open chats are re-routed with the normal rules,
    3. every lead they own moves to the new owner of its alliance.
    Nothing is lost: transcripts stay, every move leaves an audit row."""
    repo = ctx.repo
    repo.set_executive_active(exec_id, False, left_on)
    execs = repo.executives()

    alliances_moved = 0
    for a in [a for a in repo.alliances() if a.owner_exec_id == exec_id]:
        owned = {e: sum(x.owner_exec_id == e for x in repo.alliances()) for e in execs}
        heirs = [e for e in execs.values() if e.active and e.market == a.market and e.exec_id != exec_id]
        if heirs:
            heir = min(heirs, key=lambda e: (owned[e.exec_id], e.exec_id))
            repo.set_alliance_owner(a.alliance_id, heir.exec_id)
            repo.add_assignment(conv_id=None, lead_id=None, from_exec=exec_id, to_exec=heir.exec_id,
                                reason=f"alliance_owner_left:{a.alliance_id}", at=now)
            alliances_moved += 1
    alliances = {a.alliance_id: a for a in repo.alliances()}

    moved = parked = 0
    for conv in repo.open_chats_of(exec_id):
        loads = dict(repo.exec_loads())
        loads[exec_id] = 0
        d = choose_handler(alliances.get(conv["alliance_id"]), execs, loads,
                           overflow_enabled=ctx.settings.overflow_enabled,
                           blocked_statuses=ctx.settings.blocked_alliance_statuses)
        if d.queue == "supervisor":
            repo.update_conversation(conv["conv_id"], queue="supervisor", queue_reason="owner_left",
                                     handler_exec_id=None, previous_owner_id=exec_id, state="ready")
            repo.add_assignment(conv_id=conv["conv_id"], lead_id=conv["lead_id"], from_exec=exec_id,
                                to_exec=None, reason="supervisor:owner_left", at=now)
            parked += 1
        else:
            _assign(ctx, conv, d.handler_exec_id, d.queue, "owner_left", now)  # type: ignore[arg-type]
            moved += 1

    leads = 0
    for lead in repo.leads_owned_by(exec_id):
        a = alliances.get(lead["alliance_id"])
        if a and a.owner_exec_id != exec_id and execs[a.owner_exec_id].active:
            repo.update_lead(lead["lead_id"], owner_exec_id=a.owner_exec_id)
            repo.add_assignment(conv_id=None, lead_id=lead["lead_id"], from_exec=exec_id,
                                to_exec=a.owner_exec_id, reason="owner_left_company", at=now)
            leads += 1
    return {"alliances_reassigned": alliances_moved, "conversations_moved": moved,
            "sent_to_supervisor": parked, "leads_reassigned": leads}


def exec_send_message(ctx: Ctx, conv_id: str, exec_id: str, text: str, now: str) -> Row:
    """The executive answers through the company number, so the history belongs to the company."""
    conv = _conv(ctx, conv_id)
    if conv["handler_exec_id"] != exec_id:
        raise ActionError(f"{exec_id} is not the handler of {conv_id}")
    n = ctx.repo.message_count(conv_id).get("exec", 0)
    ctx.repo.add_message(wa_message_id=f"exec:{conv_id}:{n + 1}", conv_id=conv_id, role="exec",
                         kind="text", text=text, sent_at=now)
    ctx.repo.update_conversation(conv_id, last_activity_at=now)
    return ctx.repo.get_conversation(conv_id)  # type: ignore[return-value]


def sweep(ctx: Ctx, as_of: str) -> dict[str, int]:
    """Time-based rules, run on demand with an explicit clock (no timers in the slice, D6).
    - intake stalled N minutes without name+email -> supervisor queue 'incomplete_lead' (nobody is forgotten,
      executives still only receive complete leads)
    - collecting longer than the conversation window -> closed 'expired'"""
    repo, s = ctx.repo, ctx.settings
    stalled = expired = 0
    for conv in repo.collecting_conversations():
        idle = gap_seconds(as_of, conv["last_activity_at"])
        if idle > s.conversation_window_days * 86400:
            repo.update_conversation(conv["conv_id"], state="closed", queue="closed", closed_at=as_of,
                                     outcome="expired")
            expired += 1
        elif conv["queue"] == "ai_intake" and idle >= s.intake_stall_minutes * 60:
            repo.update_conversation(conv["conv_id"], queue="supervisor", queue_reason="incomplete_lead")
            stalled += 1
    return {"stalled_to_supervisor": stalled, "expired": expired}


def as_dict(row: Row) -> dict[str, Any]:
    out = dict(row)
    out["flags"] = json.loads(out.get("flags") or "[]")
    return out
