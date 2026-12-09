"""Demo: simulate a webinar (hundreds of people writing at once) and measure how fast the system answers.

`save_to_crm` (default) writes the people into the CRM you are looking at, so you can check them in the funnel,
the queues and Conversations; "Delete all data" removes them. Without it the burst runs on a THROWAWAY
database (temp file, seeded with the reference data) that is deleted at the end. By default the model is
replaced by a free stand-in that takes `model_latency_s` per call; `real_model` uses the configured model.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from leads_agent.api.deps import CtxDep, now_iso
from leads_agent.api.dispatcher import Dispatcher
from leads_agent.llm.client import SlowFakeClient
from leads_agent.service import loadtest
from leads_agent.service.funnel import queues
from leads_agent.service.process_event import Ctx
from leads_agent.store.repo import Repo, seed

router = APIRouter()


class LoadIn(BaseModel):
    people: int = Field(500, ge=1, le=500)
    model_latency_s: float = Field(2.0, ge=0, le=10)
    real_model: bool = False
    alliance_id: str = "A009"  # the webinar alliance of the dataset (E06, capacity 5)
    save_to_crm: bool = True


def _state(request: Request) -> dict[str, Any]:
    return request.app.state.loadtest


def _open_repo(stack: contextlib.ExitStack, ctx: Ctx, save_to_crm: bool) -> Repo:
    if save_to_crm:
        return ctx.repo
    tmp = stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
    repo = Repo(Path(tmp) / "burst.db")
    stack.callback(repo.close)  # runs before the folder is deleted
    seed(repo, ctx.settings.data_dir)
    return repo


async def _run(state: dict[str, Any], ctx: Ctx, body: LoadIn) -> None:
    began = time.perf_counter()
    first_reply: list[float] = []
    try:
        with contextlib.ExitStack() as stack:
            repo = _open_repo(stack, ctx, body.save_to_crm)
            llm = ctx.llm if body.real_model else SlowFakeClient(latency_s=body.model_latency_s)
            alliance = next(a for a in repo.alliances() if a.alliance_id == body.alliance_id)
            number = next(n["whatsapp_number"] for n in repo.business_numbers() if n["market"] == alliance.market)
            start = now_iso()
            run = loadtest.run_token(start)
            while repo.conversations_of_contacts([loadtest.wa_id(alliance.market, run, 0)]):
                run = (run + 1) % 10000  # these people already exist: take the next number
            people = [loadtest.person_events(i, market=alliance.market, language=alliance.language,
                                             to_number=number, referral_ref=alliance.qr_webinar_ref,
                                             start=start, run=run) for i in range(body.people)]
            dispatcher = Dispatcher(Ctx(repo, llm, ctx.settings))
            dispatcher.start()

            async def person(events: list[dict[str, Any]]) -> None:
                for step, event in enumerate(events):
                    await dispatcher.submit(event)
                    state["events_done"] += 1
                    if step == 0:
                        first_reply.append(time.perf_counter() - began)

            results = await asyncio.gather(*(person(ev) for ev in people), return_exceptions=True)
            dispatcher.stop()
            duration = time.perf_counter() - began
            stored = repo.conversations_of_contacts([ev[0]["from_wa_id"] for ev in people])
            state.update(
                status="done", duration_s=round(duration, 1), events_per_s=round(state["events_total"] / duration, 1),
                errors=sum(isinstance(r, Exception) for r in results),
                first_reply=loadtest.summarize_times(first_reply),
                stored=loadtest.summarize_conversations(stored), unowned=queues(repo)["unowned"],
            )
    except Exception as exc:  # noqa: BLE001 - show the failure in the dashboard instead of a silent task
        state.update(status="error", detail=f"{type(exc).__name__}: {exc}")


@router.post("/api/loadtest", status_code=202)
async def start_loadtest(body: LoadIn, request: Request, ctx: CtxDep) -> dict[str, Any]:
    state = _state(request)
    if state.get("status") == "running":
        raise HTTPException(409, "a load test is already running")
    if body.real_model and ctx.settings.llm_mode != "live":
        raise HTTPException(409, "real_model needs LEADS_LLM_MODE=live")
    if body.alliance_id not in {a.alliance_id for a in ctx.repo.alliances()}:
        raise HTTPException(404, "unknown alliance")
    state.clear()
    state.update(status="running", people=body.people, events_total=body.people * 3, events_done=0,
                 real_model=body.real_model, model_latency_s=None if body.real_model else body.model_latency_s,
                 alliance_id=body.alliance_id, save_to_crm=body.save_to_crm)
    request.app.state.loadtest_task = asyncio.create_task(_run(state, ctx, body))
    return state


@router.get("/api/loadtest")
async def loadtest_status(request: Request) -> dict[str, Any]:
    return _state(request)
