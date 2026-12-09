"""Request bodies of the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class WebhookEvent(BaseModel):
    """Tolerant on purpose: 'a webhook you do not control'. Extra fields are ignored."""

    model_config = ConfigDict(extra="ignore")
    wa_message_id: str
    from_wa_id: str
    to_number: str
    sent_at: str
    received_at: str | None = None
    event_id: str | None = None
    profile_name: str | None = None
    type: str = "text"
    text: str | None = ""
    referral_ref: str | None = None


class SimulateIn(BaseModel):
    wa_id: str
    to_number: str
    text: str = ""
    referral_ref: str | None = None
    type: str = "text"


class ReassignIn(BaseModel):
    to_exec_id: str


class CloseIn(BaseModel):
    outcome: str


class ExecMessageIn(BaseModel):
    exec_id: str
    text: str


class DeactivateIn(BaseModel):
    left_on: str | None = None


class MoveWaitingIn(BaseModel):
    to_exec_id: str
    count: int = 5
