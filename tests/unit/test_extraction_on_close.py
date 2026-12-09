"""The brief: 'After a conversation ends, extract five fields from it'. Closing a chat triggers it."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient, LLMResponse
from leads_agent.service import actions
from leads_agent.service.process_event import Ctx
from leads_agent.service.replay import load_events, replay
from leads_agent.store.repo import Repo, seed

DATA = Path(__file__).resolve().parents[2] / "data"
NOW = "2026-11-19T12:00:00.000Z"


class ExtractionLLM(FakeClient):
    """Intake stays on the regex baseline (like fake mode); extraction answers like a model would."""

    async def complete_json(self, *, task, system, user, key):
        if task != "extraction":
            return await super().complete_json(task=task, system=system, user=user, key=key)
        return LLMResponse(data={
            "customer_profile": "working_professional", "motivation": "career_growth", "product_offered": "none",
            "final_offer_quote": None, "purchased": False, "reason_not_purchased": "not_interested",
        }, tokens_in=100, tokens_out=20, model="stub")


def replayed(llm) -> Ctx:
    repo = Repo(":memory:")
    seed(repo, DATA)
    ctx = Ctx(repo, llm, Settings())
    asyncio.run(replay(ctx, load_events(DATA / "webhook_events.jsonl")))
    return ctx


def an_open_chat(ctx: Ctx) -> str:
    return ctx.repo.conversations("queue = 'exec'")[0]["conv_id"]


def test_extraction_is_stored_for_a_conversation():
    ctx = replayed(ExtractionLLM())
    cid = an_open_chat(ctx)
    out = asyncio.run(actions.extract_conversation(ctx, cid))
    assert out and out["customer_profile"] == "working_professional" and out["purchased"] is False
    saved = ctx.repo.get_extraction(cid)
    assert saved["reason_not_purchased"] == "not_interested" and saved["prompt_version"].startswith("extraction-")


def test_without_an_llm_nothing_is_stored_and_nothing_fails():
    ctx = replayed(FakeClient())  # FakeClient only implements the intake task
    cid = an_open_chat(ctx)
    assert asyncio.run(actions.extract_conversation(ctx, cid)) is None
    assert ctx.repo.get_extraction(cid) is None


def test_closing_through_the_api_runs_the_extraction():
    ctx = replayed(ExtractionLLM())
    cid = an_open_chat(ctx)
    with TestClient(create_app(ctx.settings, repo=ctx.repo, llm=ctx.llm)) as client:
        r = client.post(f"/api/conversations/{cid}/close", json={"outcome": "lost"})
        assert r.status_code == 200
        assert r.json()["extraction"]["motivation"] == "career_growth"
        # what the dashboard shows about the human action
        assert r.json()["outcome"] == "lost" and r.json()["closed_at"]
        lead = ctx.repo.get_lead(r.json()["lead_id"]) if r.json()["lead_id"] else None
        assert r.json()["lead_status"] == (lead["status"] if lead else None)
        assert client.get(f"/api/conversations/{cid}").json()["extraction"]["customer_profile"] == "working_professional"


def test_a_conversation_without_lead_messages_has_nothing_to_extract():
    ctx = replayed(ExtractionLLM())
    cid = an_open_chat(ctx)
    ctx.repo.db.execute("DELETE FROM messages WHERE conv_id = ? AND role = 'lead'", (cid,))
    assert asyncio.run(actions.extract_conversation(ctx, cid)) is None


def test_cost_splits_into_model_whatsapp_and_total():
    from leads_agent.service.funnel import build_report

    ctx = replayed(FakeClient())
    ctx.repo.db.execute("UPDATE llm_calls SET model='m', tokens_in=1000, tokens_out=100 WHERE rowid = 1")
    c = build_report(ctx.repo, ctx.settings)["cost"]
    s = ctx.settings
    assert c["model"]["usd"] == round((1000 * s.llm_usd_per_1m_input + 100 * s.llm_usd_per_1m_output) / 1e6, 5)
    msgs = ctx.repo.sql("SELECT c.market, COUNT(*) n FROM messages m JOIN conversations c USING (conv_id) "
                        "WHERE m.role IN ('ai','exec') AND c.queue != 'support' GROUP BY c.market")
    expected = sum(r["n"] * s.wa_usd_per_service_message[r["market"] or "LATAM"] for r in msgs)
    assert abs(c["whatsapp"]["usd"] - expected) < 1e-3  # only business -> user messages are billed
    assert c["whatsapp"]["inbound_messages"] > 0 and c["whatsapp"]["outbound_messages"] > 0
    assert abs(c["total_usd"] - (c["model"]["usd"] + c["whatsapp"]["usd"])) < 1e-3


def test_cost_per_lead_by_qr_source_is_reported():
    from leads_agent.service.funnel import build_report

    c = build_report(replayed(FakeClient()).repo, Settings())["cost"]
    assert {"webinar", "diffusion"} <= set(c["by_source"])
    wb = c["by_source"]["webinar"]
    fl = c["by_source"]["diffusion"]
    assert (wb["conversations"], wb["leads"]) == (52, 22) and (fl["conversations"], fl["leads"]) == (12, 11)
    assert wb["leads"] / wb["conversations"] < fl["leads"] / fl["conversations"]  # flyers convert far better
    assert wb["usd_per_lead"] > c["by_source"]["diffusion"]["usd_per_lead"]  # abandoned scans weigh on webinar leads
