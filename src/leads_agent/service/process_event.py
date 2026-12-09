"""The single orchestrator. Webhook, worker and replay all call `process_event` (CLAUDE.md rule).

Read it top to bottom as the life of one inbound message:
  dedupe -> pick/open conversation -> store message -> read slots -> attribute alliance ->
  FSM action -> (ask again | resolve lead + route + hand off) -> store the AI reply.

Time: only `event["received_at"]` / `["sent_at"]` are used, never the wall clock (replay determinism, D4).
There is no `await` between reading executive loads and writing the assignment, so under asyncio two
contacts can never both take the last free slot (D5/D11).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from leads_agent.config import Settings
from leads_agent.core import intake_fsm as fsm
from leads_agent.core.attribution import resolve_alliance
from leads_agent.core.models import Alliance, Attribution, Decision
from leads_agent.core.phones import normalize_phone
from leads_agent.core.routing import choose_handler
from leads_agent.core.signals import read_message
from leads_agent.core.timeutil import gap_seconds
from leads_agent.llm.client import LLMClient
from leads_agent.llm.intake_agent import PROMPT_VERSION, LLMTurn, reply_for, run_llm_turn
from leads_agent.store.repo import Repo, Row

REPLY_DEDUPE_SECONDS = 2  # A3: a burst (same second) gets one reply; a human typing back needs more


@dataclass
class Ctx:
    repo: Repo
    llm: LLMClient
    settings: Settings


@dataclass
class Result:
    status: str  # duplicate | processed
    conv_id: str | None = None


# ------------------------------------------------------------------ small helpers
def _flags(conv: Row) -> list[str]:
    return json.loads(conv["flags"] or "[]")


def _with_flag(flags: list[str], *new: str) -> list[str]:
    return flags + [f for f in new if f not in flags]


def _alliance_by_ref(ref: str | None, alliances: list[Alliance]) -> Alliance | None:
    return next((a for a in alliances if ref and ref in (a.qr_webinar_ref, a.qr_diffusion_ref)), None)


# ---------------------------------------------------------------------- main entry
async def process_event(ctx: Ctx, event: dict[str, Any]) -> Result:
    repo, settings = ctx.repo, ctx.settings
    if not repo.insert_inbox(event):  # same wa_message_id seen before: redelivery, do nothing (A1)
        return Result("duplicate")

    now, sent = event["received_at"], event["sent_at"]
    wa_id, wamid = event["from_wa_id"], event["wa_message_id"]
    phone = normalize_phone(wa_id)
    text = event.get("text") or ""
    is_text = event.get("type") == "text"
    alliances = repo.alliances()

    conv = _pick_conversation(ctx, event, alliances, phone)
    conv_id = conv["conv_id"]

    flags = _flags(conv)
    if gap_seconds(sent, conv["last_lead_sent_at"]) > 24 * 3600 and conv["last_lead_sent_at"]:
        flags = _with_flag(flags, "resumed_after_24h")  # A20: the free 24h service window had closed
    repo.add_message(wa_message_id=wamid, conv_id=conv_id, role="lead", kind=event.get("type", "text"),
                     text=text, sent_at=sent, referral_ref=event.get("referral_ref"))
    last_lead = max(filter(None, [conv["last_lead_sent_at"], sent]))
    repo.update_conversation(conv_id, last_activity_at=now, last_lead_sent_at=last_lead, flags=json.dumps(flags))

    if conv["state"] != "collecting":  # already with a person / queued: just keep the transcript
        # ...except a late QR / code that finally identifies the alliance of a lead parked as unmatched:
        # events can arrive late (brief: reliability), so re-attribute and route it properly.
        if conv["queue"] == "supervisor" and conv["queue_reason"] in ("unmatched", "unknown_code"):
            conv = _attribute(ctx, conv, alliances, _flags(conv))
            if conv["alliance_id"]:
                _route_and_hand_off(ctx, conv, alliances, phone, now)
        return Result("processed", conv_id)

    # ---- 1. read this message (deterministic baseline) ---------------------------------
    sig = read_message(text if is_text else "", expecting_name=conv["last_ai_action"] in (fsm.ASK_BOTH, fsm.ASK_NAME))
    known = bool(conv["known_lead"])
    updates: dict[str, Any] = {}
    if not known:
        if sig.name and (not conv["name"] or sent >= (conv["name_sent_at"] or "")):
            updates.update(name=sig.name, name_sent_at=sent)
        if sig.email and (not conv["email"] or sent >= (conv["email_sent_at"] or "")):
            updates.update(email=sig.email, email_sent_at=sent, email_invalid_seen=0)
        elif sig.email_invalid and not conv["email"]:
            updates["email_invalid_seen"] = 1
    if sig.language:
        updates["language"] = sig.language
        flags = _with_flag(flags, "lang_detected")
    if sig.family_beneficiary:
        flags = _with_flag(flags, "beneficiary_family", "verify_eligibility")
    if sig.support:
        updates["intent"] = "support"
    repo.update_conversation(conv_id, **updates, flags=json.dumps(flags))
    conv = repo.get_conversation(conv_id)

    # ---- 2. which alliance? (recomputed from ALL evidence each time: order-independent) ---
    conv = _attribute(ctx, conv, alliances, flags)
    flags = _flags(conv)

    # ---- 3. FSM decides the action; the LLM words it and may add a name / support intent ---
    action = _action(conv, media=not is_text)
    turn = LLMTurn(None, False, None, fallback_reason="not_needed")
    if is_text and action not in (fsm.NO_REPLY,):
        turn = await run_llm_turn(
            ctx.llm, wamid=wamid, text=text, language=conv["language"], action=action,
            timeout_s=settings.llm_timeout_s, lead_email=conv["email"], lead_phone=phone,
        )
        repo.record_llm_call(call_key=f"intake:{wamid}:{PROMPT_VERSION}", conv_id=conv_id, task="intake",
                             model=turn.model or "none", tokens_in=turn.tokens_in, tokens_out=turn.tokens_out,
                             cached=turn.cached, fallback_reason=turn.fallback_reason,
                             latency_ms=turn.latency_ms, ttft_ms=turn.ttft_ms)
        extra: dict[str, Any] = {}
        if turn.name and not conv["name"] and not known:
            extra.update(name=turn.name, name_sent_at=sent)
        if turn.support:
            extra["intent"] = "support"
        if extra:
            repo.update_conversation(conv_id, **extra)
            conv = repo.get_conversation(conv_id)
            new_action = _action(conv, media=not is_text)
            if new_action != action:  # the LLM changed the picture: its wording no longer fits
                action, turn = new_action, LLMTurn(None, False, None, fallback_reason="action_changed")

    # ---- 4. act ------------------------------------------------------------------------
    reply_action = action
    if action in (fsm.HANDOFF, fsm.SUPPORT):
        conv = _route_and_hand_off(ctx, conv, alliances, phone, now)
    _send_ai_reply(ctx, conv, reply_action, turn, event, now)
    return Result("processed", conv_id)


# ------------------------------------------------------------------- conversation
def _pick_conversation(ctx: Ctx, event: dict[str, Any], alliances: list[Alliance], phone: str | None) -> Row:
    repo = ctx.repo
    now, sent = event["received_at"], event["sent_at"]
    conv = repo.open_conversation(event["from_wa_id"])
    ref_alliance = _alliance_by_ref(event.get("referral_ref"), alliances)
    if conv:
        window = ctx.settings.conversation_window_days * 86400
        expired = conv["state"] in ("collecting", "ready") and gap_seconds(sent, conv["last_activity_at"]) > window
        switched = bool(
            ref_alliance and conv["alliance_id"] and conv["match_method"] == "referral"
            and ref_alliance.alliance_id != conv["alliance_id"]
        )
        if expired or switched:
            repo.update_conversation(conv["conv_id"], state="closed", queue="closed", closed_at=now,
                                     outcome="expired" if expired else "superseded")
            conv = None
    if conv:
        return conv

    number = repo.business_number(event["to_number"]) or {}
    lead = repo.lead_by_phone(phone)
    fields: dict[str, Any] = dict(
        wa_id=event["from_wa_id"], business_number=event["to_number"], market=number.get("market"),
        language=number.get("default_language", "es"), state="collecting", queue="ai_intake",
        first_inbound_at=now, last_activity_at=now, known_lead=int(bool(lead)), flags="[]",
    )
    if lead:  # A15: a customer we already know never gets asked for name/email again
        fields.update(lead_id=lead["lead_id"], name=lead["full_name"], email=lead["email"])
    return repo.get_conversation(repo.create_conversation(**fields))  # type: ignore[return-value]


def _attribute(ctx: Ctx, conv: Row, alliances: list[Alliance], flags: list[str]) -> Row:
    repo = ctx.repo
    msgs = repo.messages(conv["conv_id"], role="lead")
    lead = repo.get_lead(conv["lead_id"]) if conv["lead_id"] else None
    a = resolve_alliance(
        referral_refs=[m["referral_ref"] for m in msgs if m["referral_ref"]],
        lead_texts=[m["text"] for m in msgs if m["text"]],
        lead_phone=normalize_phone(conv["wa_id"]),
        alliances=alliances,
        prior_alliance_id=lead["alliance_id"] if lead else None,
    )
    flags = [f for f in flags if f != "unverified_alliance"]
    if a.alliance_id and not a.verified:
        flags.append("unverified_alliance")
    if lead and a.alliance_id and a.alliance_id != lead["alliance_id"]:
        flags = _with_flag(flags, "verify_eligibility", "alliance_changed")  # A13: Sofía
    fields: dict[str, Any] = dict(
        alliance_id=a.alliance_id, source=a.source, match_method=a.method,
        verified=int(a.verified), unknown_code=a.unknown_code, flags=json.dumps(flags),
    )
    if a.alliance_id and "lang_detected" not in flags:  # no clear language from the lead: alliance's
        fields["language"] = next(x.language for x in alliances if x.alliance_id == a.alliance_id)
    repo.update_conversation(conv["conv_id"], **fields)
    return repo.get_conversation(conv["conv_id"])  # type: ignore[return-value]


def _action(conv: Row, *, media: bool) -> str:
    return fsm.next_action(fsm.IntakeState(
        name=conv["name"], email=conv["email"], email_invalid_seen=bool(conv["email_invalid_seen"]),
        intent=conv["intent"], last_message_is_media=media,
    ))


# ------------------------------------------------------------------- hand-off
def _route_and_hand_off(ctx: Ctx, conv: Row, alliances: list[Alliance], phone: str | None, now: str) -> Row:
    repo, settings = ctx.repo, ctx.settings
    conv_id = conv["conv_id"]
    flags = _flags(conv)
    lead = repo.get_lead(conv["lead_id"]) if conv["lead_id"] else None

    # Lead resolution (A6): phone already matched at conversation creation; otherwise the email is the key.
    if not lead and conv["intent"] != "support":
        lead = repo.lead_by_email(conv["email"])
        if lead:
            repo.add_lead_phone(lead["lead_id"], phone) if phone else None
            if not conv["alliance_id"]:  # unknown code but a known email -> fall back to the lead's alliance
                a = Attribution(lead["alliance_id"], "prior", "prior_lead")
                repo.update_conversation(conv_id, alliance_id=a.alliance_id, source=a.source, match_method=a.method)
                conv = repo.get_conversation(conv_id)  # type: ignore[assignment]

    alliance = next((x for x in alliances if x.alliance_id == conv["alliance_id"]), None)
    execs = repo.executives()
    if conv["intent"] == "support":  # A16: existing student with a platform problem
        decision = Decision("support", None, "support")
    else:
        hot = bool(
            lead and alliance and lead["owner_exec_id"] == alliance.owner_exec_id
            and execs.get(alliance.owner_exec_id) and execs[alliance.owner_exec_id].active
        )
        decision = choose_handler(
            alliance, execs, repo.exec_loads(), unknown_code=bool(conv["unknown_code"]) and not alliance,
            overflow_enabled=settings.overflow_enabled, hot=hot, blocked_statuses=settings.blocked_alliance_statuses,
        )

    previous_owner = lead["owner_exec_id"] if lead else None
    if conv["intent"] != "support":
        if lead:
            changes: dict[str, Any] = {"last_inbound_at": now}
            if alliance:
                changes["alliance_id"] = alliance.alliance_id
            if decision.handler_exec_id:
                changes["owner_exec_id"] = decision.handler_exec_id
            repo.update_lead(lead["lead_id"], **changes)
            lead_id = lead["lead_id"]
            if decision.handler_exec_id and previous_owner != decision.handler_exec_id:
                flags = _with_flag(flags, "owner_changed")
        else:
            lead_id = repo.create_lead(
                full_name=conv["name"], email=conv["email"], alliance_id=conv["alliance_id"],
                owner_exec_id=decision.handler_exec_id, phone=phone, at=now,
            )
    else:
        lead_id = lead["lead_id"] if lead else None

    with_exec = decision.queue == "exec"
    repo.update_conversation(
        conv_id, lead_id=lead_id, queue=decision.queue, queue_reason=decision.reason,
        handler_exec_id=decision.handler_exec_id, previous_owner_id=previous_owner,
        state="handed_off" if with_exec else "ready", ready_at=now,
        handed_off_at=now if with_exec else None, flags=json.dumps(flags),
    )
    repo.add_assignment(conv_id=conv_id, lead_id=lead_id, from_exec=previous_owner, to_exec=decision.handler_exec_id,
                        reason=f"{decision.queue}:{decision.reason}", at=now)
    return repo.get_conversation(conv_id)  # type: ignore[return-value]


# ---------------------------------------------------------------------- AI reply
def _send_ai_reply(ctx: Ctx, conv: Row, action: str, turn: LLMTurn, event: dict[str, Any], now: str) -> None:
    repo = ctx.repo
    if action == fsm.NO_REPLY:
        return
    # A3: do not greet twice when two messages land within seconds
    if conv["last_ai_action"] == action and gap_seconds(now, conv["last_ai_reply_at"]) < REPLY_DEDUPE_SECONDS:
        return
    text, source = reply_for(turn, action, conv["language"])
    repo.add_message(wa_message_id=f"ai:{event['wa_message_id']}", conv_id=conv["conv_id"], role="ai",
                     kind="text", text=text, sent_at=now, meta=source)
    repo.update_conversation(
        conv["conv_id"], last_ai_action=action, last_ai_reply_at=now,
        first_reply_at=conv["first_reply_at"] or now,
    )
