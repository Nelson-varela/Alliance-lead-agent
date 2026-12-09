"""Read side: the supervisor's report, funnel, conversation list and transcripts."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from leads_agent.api.deps import CtxDep, conversation_view
from leads_agent.service.funnel import build_report, funnel

router = APIRouter()

_LIST_FIELDS = ("conv_id", "wa_id", "name", "email", "alliance_id", "source", "queue", "queue_reason",
                "handler_exec_id", "state", "outcome")


@router.get("/api/report")
async def report(ctx: CtxDep) -> dict[str, Any]:
    return build_report(ctx.repo, ctx.settings)


@router.get("/funnel")
async def funnel_endpoint(ctx: CtxDep, group_by: str = "alliance") -> list[dict[str, Any]]:
    try:
        return funnel(ctx.repo, group_by)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/conversations")
async def conversations(ctx: CtxDep, queue: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    return [{k: row[k] for k in _LIST_FIELDS} for row in ctx.repo.list_conversations(queue)[:limit]]


@router.get("/api/leads")
async def leads(ctx: CtxDep) -> list[dict[str, Any]]:
    """Every lead in the CRM (historical + created by the agent) with owner, status and latest conversation."""
    return ctx.repo.leads_overview()


@router.get("/api/conversations/{conv_id}")
async def conversation(conv_id: str, ctx: CtxDep) -> dict[str, Any]:
    return conversation_view(ctx, conv_id)


@router.get("/api/meta")
async def meta(ctx: CtxDep) -> dict[str, Any]:
    """What the UI needs to build its pickers."""
    return {
        "business_numbers": ctx.repo.business_numbers(),
        "alliances": ctx.repo.alliance_rows(),
        "executives": ctx.repo.executive_rows(),
        "llm_mode": ctx.settings.llm_mode,
    }
