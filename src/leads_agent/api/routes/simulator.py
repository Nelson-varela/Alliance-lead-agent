"""Demo only: write as a lead from the UI, and replay the sample file. Same pipeline as the webhook."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from leads_agent.api.deps import CtxDep, DispatcherDep, conversation_view, now_iso, stamp
from leads_agent.api.schemas import SimulateIn, WebhookEvent
from leads_agent.llm import streaming
from leads_agent.llm.intake_agent import PROMPT_VERSION as INTAKE_PROMPT
from leads_agent.service.reliability_demo import run_demo
from leads_agent.service.replay import load_events, replay
from leads_agent.store.repo import seed

router = APIRouter()


def _simulated_event(body: SimulateIn) -> dict[str, Any]:
    now = now_iso()
    return stamp(WebhookEvent(
        wa_message_id=f"sim.{uuid.uuid4().hex[:16]}", event_id=f"sim_{uuid.uuid4().hex[:8]}",
        from_wa_id=body.wa_id, to_number=body.to_number, sent_at=now, received_at=now,
        type=body.type, text=body.text, referral_ref=body.referral_ref,
    ))


def _line(**event: Any) -> str:
    return json.dumps(event) + "\n"


@router.post("/api/simulate")
async def simulate(body: SimulateIn, ctx: CtxDep, dispatcher: DispatcherDep) -> dict[str, Any]:
    """One inbound message, processed synchronously; returns the conversation."""
    result = await dispatcher.submit(_simulated_event(body))
    return conversation_view(ctx, result.conv_id)


@router.post("/api/simulate/stream")
async def simulate_stream(body: SimulateIn, ctx: CtxDep, dispatcher: DispatcherDep) -> StreamingResponse:
    """Same as /api/simulate, but streams the agent's reply as it is written (NDJSON: delta / reset / final).
    The streamed text is a preview; `final` carries the stored reply (after guardrails) and replaces it."""
    event = _simulated_event(body)
    key = f"intake:{event['wa_message_id']}:{INTAKE_PROMPT}"
    sink = streaming.register(key)
    future = dispatcher.submit(event)

    async def events():
        try:
            while not (future.done() and sink.queue.empty()):
                try:
                    kind, text = await asyncio.wait_for(sink.queue.get(), 0.05)
                except TimeoutError:
                    continue
                yield _line(type=kind, text=text)
            try:
                view = conversation_view(ctx, future.result().conv_id)
                yield _line(type="final", streamed=sink.streamed, conversation=view)
            except Exception as exc:  # noqa: BLE001 - tell the UI instead of cutting the stream
                yield _line(type="error", detail=str(exc))
        finally:
            streaming.unregister(key)

    return StreamingResponse(events(), media_type="application/x-ndjson")


@router.post("/api/replay")
async def replay_sample(ctx: CtxDep) -> dict[str, int]:
    """Replay data/webhook_events.jsonl into the live database (idempotent: a second call is all duplicates)."""
    return await replay(ctx, load_events(ctx.settings.data_dir / "webhook_events.jsonl"))


@router.post("/api/reset")
async def reset_data(request: Request, ctx: CtxDep) -> dict[str, int]:
    """Demo only: delete every conversation, lead and cost record, then load the dataset's reference data
    again (alliances, executives, numbers, existing leads), as on a fresh install."""
    if request.app.state.loadtest.get("status") == "running":
        raise HTTPException(409, "a load test is running; wait for it to finish")
    ctx.repo.wipe()
    request.app.state.loadtest = {"status": "idle"}
    return seed(ctx.repo, ctx.settings.data_dir)


@router.post("/api/demo/reliability")
async def reliability_demo(ctx: CtxDep) -> dict[str, Any]:
    """Demo only: duplicate delivery, same person from a new phone, and a full re-delivery, with evidence."""
    return await run_demo(ctx, now_iso())
