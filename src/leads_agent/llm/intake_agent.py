"""One intake turn: deterministic baseline (core/signals) + optional LLM wording, with guaranteed fallback.

The LLM never decides routing and its reply is checked by guardrails before use (DECISIONS D3).
Any failure -> the template reply. So the first reply never depends on the LLM being up."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from leads_agent.core.guardrails import check_reply
from leads_agent.core.signals import valid_name
from leads_agent.core.templates import template_reply
from leads_agent.llm.client import LLMClient, LLMError

PROMPT_VERSION = "intake-v1"
_SYSTEM = (Path(__file__).parent / "prompts" / "intake.md").read_text("utf-8")


class IntakeOut(BaseModel):
    reply: str = ""
    name: str | None = None
    intent: Literal["sales", "support", "other"] = "other"
    code_or_company: str | None = None


@dataclass
class LLMTurn:
    name: str | None  # validated full name proposed by the LLM, if any
    support: bool
    reply: str | None  # LLM wording that passed guardrails; None -> use the template
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    cached: bool = False
    fallback_reason: str | None = None
    latency_ms: int = 0
    ttft_ms: int = 0


async def run_llm_turn(
    client: LLMClient,
    *,
    wamid: str,
    text: str,
    language: str,
    action: str,
    timeout_s: float,
    lead_email: str | None,
    lead_phone: str | None,
) -> LLMTurn:
    """`action` is already decided by the FSM. We only ask the LLM to word it and read the name."""
    if not text.strip():  # media message: nothing for the LLM to read
        return LLMTurn(None, False, None, fallback_reason="no_text")
    user = (
        f"language: {language}\nnext_action: {action}\n"
        f"<lead_message>\n{text}\n</lead_message>"
    )
    key = f"intake:{wamid}:{PROMPT_VERSION}"
    last: Exception | None = None
    for _ in range(2):  # one retry, then the template
        try:
            resp = await asyncio.wait_for(
                client.complete_json(task="intake", system=_SYSTEM, user=user, key=key), timeout_s
            )
            out = IntakeOut.model_validate(resp.data)
        except (TimeoutError, LLMError, ValidationError) as exc:
            last = exc
            continue
        reply: str | None = out.reply.strip() or None
        reason = None
        if reply:
            problems = check_reply(reply, language=language, lead_email=lead_email, lead_phone=lead_phone, action=action)
            if problems:
                reply, reason = None, "guardrail:" + ",".join(sorted(set(problems)))
        return LLMTurn(
            name=valid_name(out.name),
            support=out.intent == "support",
            reply=reply,
            tokens_in=resp.tokens_in,
            tokens_out=resp.tokens_out,
            model=resp.model,
            cached=resp.cached,
            fallback_reason=reason,
            latency_ms=resp.latency_ms,
            ttft_ms=resp.ttft_ms,
        )
    return LLMTurn(None, False, None, fallback_reason=f"llm_error:{type(last).__name__}")


def reply_for(turn: LLMTurn, action: str, language: str) -> tuple[str, str]:
    """Return (text, source). source tells reports whether the LLM or the template spoke."""
    if turn.reply:
        return turn.reply, "llm"
    return template_reply(action, language), "template"
