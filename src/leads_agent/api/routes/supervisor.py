"""Write side: what supervisors and executives do. Each route is a thin call into `service/actions.py`."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from leads_agent.api.deps import CtxDep, conversation_view, now_iso
from leads_agent.api.schemas import CloseIn, DeactivateIn, ExecMessageIn, MoveWaitingIn, ReassignIn
from leads_agent.service import actions

router = APIRouter()


def _run(action, *args):
    """A broken business rule is the caller's fault: 400 with the reason."""
    try:
        return action(*args)
    except actions.ActionError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/conversations/{conv_id}/reassign")
async def reassign(conv_id: str, body: ReassignIn, ctx: CtxDep) -> dict[str, Any]:
    _run(actions.reassign, ctx, conv_id, body.to_exec_id, now_iso())
    return conversation_view(ctx, conv_id)


@router.post("/api/conversations/{conv_id}/close")
async def close(conv_id: str, body: CloseIn, ctx: CtxDep) -> dict[str, Any]:
    _run(actions.close_conversation, ctx, conv_id, body.outcome, now_iso())
    await actions.extract_conversation(ctx, conv_id)  # the conversation ended: label it (no-op without an LLM)
    return conversation_view(ctx, conv_id)


@router.post("/api/conversations/{conv_id}/extract")
async def extract_now(conv_id: str, ctx: CtxDep) -> dict[str, Any]:
    """(Re)run the post-conversation extraction on demand."""
    if await actions.extract_conversation(ctx, conv_id) is None:
        raise HTTPException(409, "nothing to extract (no lead messages) or the LLM is unavailable")
    return conversation_view(ctx, conv_id)


@router.post("/api/conversations/{conv_id}/messages")
async def exec_message(conv_id: str, body: ExecMessageIn, ctx: CtxDep) -> dict[str, Any]:
    _run(actions.exec_send_message, ctx, conv_id, body.exec_id, body.text, now_iso())
    return conversation_view(ctx, conv_id)


@router.post("/api/executives/{exec_id}/deactivate")
async def deactivate(exec_id: str, body: DeactivateIn, ctx: CtxDep) -> dict[str, int]:
    if exec_id not in ctx.repo.executives():
        raise HTTPException(404, "unknown executive")
    now = now_iso()
    return actions.deactivate_executive(ctx, exec_id, body.left_on or now[:10], now)


@router.post("/api/sweep")
async def sweep(ctx: CtxDep, as_of: str | None = None) -> dict[str, int]:
    return actions.sweep(ctx, as_of or now_iso())


@router.post("/api/executives/{exec_id}/move-waiting")
async def move_waiting(exec_id: str, body: MoveWaitingIn, ctx: CtxDep) -> dict[str, int]:
    """Move the oldest chats waiting for `exec_id` to another executive (supervisor bulk action)."""
    if exec_id not in ctx.repo.executives():
        raise HTTPException(404, "unknown executive")
    return _run(actions.move_waiting, ctx, exec_id, body.to_exec_id, body.count, now_iso())
