"""What the routes share. This is the EDGE, so it may read the wall clock; the services never do."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request

from leads_agent.api.dispatcher import Dispatcher
from leads_agent.api.schemas import WebhookEvent
from leads_agent.service import actions
from leads_agent.service.process_event import Ctx


def get_ctx(request: Request) -> Ctx:
    return request.app.state.ctx


def get_dispatcher(request: Request) -> Dispatcher:
    return request.app.state.dispatcher


CtxDep = Annotated[Ctx, Depends(get_ctx)]
DispatcherDep = Annotated[Dispatcher, Depends(get_dispatcher)]


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def stamp(event: WebhookEvent) -> dict[str, Any]:
    """Validated webhook body -> the event dict the orchestrator takes."""
    d = event.model_dump()
    d["received_at"] = d["received_at"] or now_iso()
    d["text"] = d["text"] or ""
    return d


def conversation_view(ctx: Ctx, conv_id: str) -> dict[str, Any]:
    conv = ctx.repo.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "unknown conversation")
    lead = ctx.repo.get_lead(conv["lead_id"]) if conv["lead_id"] else None
    return {**actions.as_dict(conv), "messages": ctx.repo.messages(conv_id),
            "lead_status": lead["status"] if lead else None,
            "extraction": ctx.repo.get_extraction(conv_id)}
