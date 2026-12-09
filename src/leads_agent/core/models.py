"""Plain data types shared by the pure rules. No behaviour here."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Alliance:
    alliance_id: str
    company_name: str
    code: str
    country: str
    language: str
    market: str  # MX | BR | LATAM
    owner_exec_id: str
    status: str  # active | paused | ended
    qr_webinar_ref: str
    qr_diffusion_ref: str


@dataclass(frozen=True)
class Executive:
    exec_id: str
    name: str
    market: str
    active: bool
    max_concurrent_chats: int


@dataclass(frozen=True)
class Attribution:
    """Which alliance a conversation belongs to, and how we know."""

    alliance_id: str | None
    # webinar | diffusion | typed | company | prior | None  (the funnel's "QR source" dimension)
    source: str | None = None
    # referral | exact_code | company_name | fuzzy_code | prior_lead | None
    method: str | None = None
    verified: bool = True  # False for company-name / fuzzy matches: a human should confirm
    unknown_code: str | None = None  # a code was typed but matches nothing (-> supervisor reason)


@dataclass(frozen=True)
class Decision:
    """Where a conversation goes after the lead is ready."""

    queue: str  # exec | exec_waiting | supervisor | support
    handler_exec_id: str | None  # the accountable human (for exec_waiting: the alliance owner)
    reason: str
    overflowed: bool = False
