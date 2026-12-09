"""Webinar workload: N synthetic people scan the same QR at once and then answer the agent.

Pure helpers (no IO, no clock): they build the inbound events and summarise the timings. The runner, which
needs the event queues, lives in `api/routes/loadtest.py`. Everything here is fictional: the phone numbers
and the example.com emails belong to nobody, and nothing is ever sent.
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Any

from leads_agent.core.timeutil import parse_iso

FIRST_NAMES = ["Ana", "Luis", "Marta", "Pedro", "Sofia", "Diego", "Carla", "Tomas", "Julia", "Bruno", "Lucia", "Mateo"]
LAST_NAMES = ["Souza", "Lima", "Diaz", "Rojas", "Costa", "Vega", "Pinto", "Mora", "Silva", "Reyes", "Cruz", "Luna"]
PHONE_PREFIX = {"MX": "52155", "BR": "55119", "LATAM": "57300"}  # fictional numbers: nothing is ever sent
GREETING = {"pt": "Oi! Quero informações sobre o curso de inglês", "es": "Hola! Quiero información del curso de inglés"}
STEP_SECONDS = 8  # a person takes a few seconds to answer; also keeps clear of the same-second reply dedupe


def _name(i: int) -> str:
    return f"{FIRST_NAMES[i % len(FIRST_NAMES)]} {LAST_NAMES[(i // len(FIRST_NAMES)) % len(LAST_NAMES)]}"


def run_token(start: str) -> int:
    """A 4-digit number for this run (from the clock time it started), so a second burst saved in the CRM
    brings NEW people instead of repeating the first one's messages (which would all be duplicates)."""
    t = parse_iso(start)
    return (t.hour * 3600 + t.minute * 60 + t.second) // 10 % 10000


def wa_id(market: str, run: int, i: int) -> str:
    return f"{PHONE_PREFIX.get(market, PHONE_PREFIX['LATAM'])}{run:04d}{i:04d}"


def person_events(i: int, *, market: str, language: str, to_number: str, referral_ref: str,
                  start: str, run: int = 0) -> list[dict[str, Any]]:
    """The three messages of person `i`: the QR greeting, the name, the email."""
    name = _name(i)
    email = f"{name.lower().replace(' ', '.')}.{run}.{i}@example.com"
    contact = wa_id(market, run, i)
    texts = [GREETING.get(language, GREETING["es"]), name, email]
    t0 = parse_iso(start)
    events = []
    for step, text in enumerate(texts):
        at = (t0 + timedelta(seconds=step * STEP_SECONDS)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        events.append({
            "event_id": f"load_{run}_{i}_{step}", "wa_message_id": f"wamid.load.{run}.{i}.{step}", "from_wa_id": contact,
            "to_number": to_number, "profile_name": "", "type": "text", "text": text,
            "referral_ref": referral_ref if step == 0 else None, "sent_at": at, "received_at": at,
        })
    return events


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * p))]


def summarize_times(first_reply_s: list[float]) -> dict[str, float | int]:
    """Time from the start of the burst until each person got their first reply."""
    return {
        "median_s": round(percentile(first_reply_s, 0.5), 1),
        "p95_s": round(percentile(first_reply_s, 0.95), 1),
        "max_s": round(max(first_reply_s, default=0.0), 1),
        "under_60s": sum(t <= 60 for t in first_reply_s),
        "people": len(first_reply_s),
    }


def summarize_conversations(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the burst's people ended up, read back from the stored conversations."""
    return {
        "conversations": len(rows),
        "leads": sum(bool(r["lead_id"]) for r in rows),
        "with_executive": sum(r["queue"] == "exec" for r in rows),
        "waiting": sum(r["queue"] == "exec_waiting" for r in rows),
        "other_queues": dict(Counter(r["queue"] for r in rows if r["queue"] not in ("exec", "exec_waiting"))),
        "by_executive": dict(sorted(Counter(r["handler_exec_id"] for r in rows if r["handler_exec_id"]).items())),
        "first_conv": rows[0]["conv_id"] if rows else None,
        "last_conv": rows[-1]["conv_id"] if rows else None,
    }
