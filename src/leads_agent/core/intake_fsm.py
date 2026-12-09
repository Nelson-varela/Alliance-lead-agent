"""The intake agent's state machine. CODE decides what happens next; the LLM only words the reply
(DECISIONS D3). That is what makes the agent safe against prompt injection and easy to change."""

from __future__ import annotations

from dataclasses import dataclass

# Actions the LLM is told to carry out in its reply.
ASK_BOTH = "ask_name_and_email"
ASK_NAME = "ask_name"
ASK_EMAIL = "ask_email"
ASK_VALID_EMAIL = "ask_valid_email"  # an email was sent but it is malformed (no TLD)
ASK_TEXT = "ask_text_message"  # audio / image: we cannot read it
HANDOFF = "handoff"  # name + email captured: tell the lead an executive will write
SUPPORT = "support"  # existing student with a platform problem
NO_REPLY = "no_reply"  # nothing to say (e.g. the lead is already with an executive)


@dataclass(frozen=True)
class IntakeState:
    name: str | None
    email: str | None  # normalized, valid
    email_invalid_seen: bool = False
    intent: str = "sales"  # sales | support | other
    last_message_is_media: bool = False
    already_handed_off: bool = False


def next_action(s: IntakeState) -> str:
    if s.already_handed_off:
        return NO_REPLY
    if s.intent == "support":
        return SUPPORT
    if s.name and s.email:
        return HANDOFF
    if s.last_message_is_media and not s.name and not s.email:
        return ASK_TEXT
    if s.email_invalid_seen and not s.email:
        return ASK_VALID_EMAIL
    if not s.name and not s.email:
        return ASK_BOTH
    return ASK_EMAIL if s.name else ASK_NAME


def is_ready_for_handoff(s: IntakeState) -> bool:
    """Only a lead with BOTH a name and a valid email reaches an executive (brief: 'Handoff')."""
    return bool(s.name and s.email) and s.intent != "support"
