"""Live proof of the reliability rules, for a demo: three checks run on the CRM itself through the same
`process_event` the webhook uses, each returning what it did and the evidence (ids, counts, a fingerprint).

1. The same WhatsApp message delivered twice (new event_id, same wa_message_id) is stored once.
2. The same person writing from a second phone, email typed differently, stays ONE lead.
3. Re-sending everything again, in reverse order, changes nothing (same database fingerprint).
   If the sample file is loaded, it is replayed too: 147 duplicates, same fingerprint.

People are fictional (example.com, numbers nobody owns); each run uses new ones so it can be repeated.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any

from leads_agent.core.timeutil import parse_iso
from leads_agent.service.process_event import Ctx, process_event
from leads_agent.service.replay import load_events, replay

DEMO_PREFIX = "52155"  # MX mobile format; fictional numbers, nothing is ever sent


def fingerprint(ctx: Ctx) -> str:
    dump = json.dumps(ctx.repo.canonical_dump(), sort_keys=True, default=str)
    return hashlib.sha256(dump.encode()).hexdigest()[:12]


def _stamp(base: str, seconds: int) -> str:
    return (parse_iso(base) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def run_demo(ctx: Ctx, now: str) -> dict[str, Any]:
    repo = ctx.repo
    alliance = next((a for a in repo.alliances() if a.market == "MX" and a.status == "active"), repo.alliances()[0])
    number = next(n["whatsapp_number"] for n in repo.business_numbers() if n["market"] == alliance.market)
    run = (parse_iso(now).hour * 3600 + parse_iso(now).minute * 60 + parse_iso(now).second) // 10 % 10000
    while repo.conversations_of_contacts([f"{DEMO_PREFIX}{run:04d}0001"]):
        run = (run + 1) % 10000
    sent: list[dict[str, Any]] = []
    clock = 0

    async def send(contact: int, text: str, *, ref: str | None = None) -> Any:
        nonlocal clock
        clock += 8
        event = {"event_id": f"evt_demo_{run}_{len(sent)}", "wa_message_id": f"wamid.demo.{run}.{len(sent)}",
                 "from_wa_id": f"{DEMO_PREFIX}{run:04d}{contact:04d}", "to_number": number, "profile_name": "",
                 "type": "text", "text": text, "referral_ref": ref,
                 "sent_at": _stamp(now, clock), "received_at": _stamp(now, clock + 1)}
        sent.append(event)
        return await process_event(ctx, event)

    checks = []

    # 1. the same message delivered twice
    first = await send(1, "Hola, quiero información del curso", ref=alliance.qr_webinar_ref)
    before = len(repo.messages(first.conv_id))
    redelivery = {**sent[-1], "event_id": f"evt_demo_{run}_redelivery", "received_at": _stamp(now, clock + 30)}
    again = await process_event(ctx, redelivery)
    after = len(repo.messages(first.conv_id))
    checks.append({
        "title": "The same WhatsApp message arrives twice",
        "passed": first.status == "processed" and again.status == "duplicate" and before == after,
        "evidence": f"{sent[-1]['wa_message_id']}: first delivery {first.status}; redelivery with a new event_id "
                    f"{again.status}. Messages stored in the conversation: {before} before, {after} after.",
        "conv_ids": [first.conv_id],
    })

    # 2. the same person from a second phone, email typed differently
    email = f"laura.prueba.{run}@example.com"
    for text in ("Hola, quiero información", "Laura Prueba", email):
        a = await send(2, text, ref=alliance.qr_webinar_ref if text.startswith("Hola") else None)
    typed = f"  Laura.Prueba.{run}@EXAMPLE.com "
    for text in ("Hola, me cambié de número", "Laura Prueba", typed):
        b = await send(3, text, ref=alliance.qr_webinar_ref if text.startswith("Hola") else None)
    lead_a = repo.get_conversation(a.conv_id)["lead_id"]
    lead_b = repo.get_conversation(b.conv_id)["lead_id"]
    checks.append({
        "title": "The same person writes again from another phone",
        "passed": bool(lead_a) and lead_a == lead_b,
        "evidence": f"Phone 1 typed {email} -> {a.conv_id}, lead {lead_a}. Phone 2 typed '{typed}' -> {b.conv_id}, "
                    f"lead {lead_b}. Two conversations, {'one lead' if lead_a == lead_b else 'TWO leads'}.",
        "conv_ids": [a.conv_id, b.conv_id],
    })

    # 3. everything again, in reverse order (late and out-of-order deliveries)
    print_before = fingerprint(ctx)
    resend = await replay(ctx, list(reversed(sent)))
    sample = None
    sample_events = load_events(ctx.settings.data_dir / "webhook_events.jsonl")
    if repo.conversations_of_contacts([sample_events[0]["from_wa_id"]]):  # only if the sample is already loaded
        sample = await replay(ctx, sample_events)
    print_after = fingerprint(ctx)
    evidence = f"Re-sent the {len(sent)} demo messages in reverse order: {resend['processed']} processed, " \
               f"{resend['duplicate']} duplicates."
    if sample:
        evidence += f" Replayed the sample file: {sample['processed']} processed, {sample['duplicate']} duplicates."
    else:
        evidence += " (Press 'Replay sample file' first to include the 147 dataset events in this check.)"
    evidence += f" Database fingerprint {print_before} before, {print_after} after."
    checks.append({
        "title": "Everything is delivered again, late and out of order",
        "passed": resend["processed"] == 0 and (not sample or sample["processed"] == 0) and print_before == print_after,
        "evidence": evidence,
        "conv_ids": [],
    })
    return {"passed": all(c["passed"] for c in checks), "checks": checks, "alliance_id": alliance.alliance_id}
