"""Inbound WhatsApp events. Answers 202 at once; `?wait=true` blocks for the result (tests, demos)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter

from leads_agent.api.deps import DispatcherDep, stamp
from leads_agent.api.schemas import WebhookEvent

router = APIRouter()


@router.post("/webhooks/whatsapp", status_code=202)
async def webhook(body: WebhookEvent | list[WebhookEvent], dispatcher: DispatcherDep,
                  wait: bool = False) -> dict[str, Any]:
    events = [stamp(e) for e in (body if isinstance(body, list) else [body])]
    futures = [dispatcher.submit(e) for e in events]
    if not wait:
        return {"accepted": len(events)}
    results = await asyncio.gather(*futures, return_exceptions=True)
    return {"accepted": len(events), "results": [
        {"status": r.status, "conv_id": r.conv_id} if not isinstance(r, BaseException) else {"error": str(r)}
        for r in results]}
