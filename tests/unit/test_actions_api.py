"""Supervisor actions and the HTTP layer, on the fully replayed dataset."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.service import actions
from leads_agent.service.funnel import build_report
from leads_agent.service.process_event import Ctx
from leads_agent.service.replay import load_events, replay
from leads_agent.store.repo import Repo, seed

DATA = Path(__file__).resolve().parents[2] / "data"
NOW = "2026-11-19T12:00:00.000Z"


@pytest.fixture()
def ctx() -> Ctx:
    repo = Repo(":memory:")
    seed(repo, DATA)
    c = Ctx(repo, FakeClient(), Settings())
    asyncio.run(replay(c, load_events(DATA / "webhook_events.jsonl")))
    return c


def by_wa(ctx: Ctx, wa_id: str) -> dict:
    return ctx.repo.conversations("wa_id = ?", (wa_id,))[0]


def test_closing_a_chat_promotes_the_head_of_the_fifo(ctx):
    waiting = ctx.repo.waiting_for("BR")
    assert len(waiting) == 4
    victim = ctx.repo.conversations("handler_exec_id = 'E06' AND queue = 'exec'")[0]
    actions.close_conversation(ctx, victim["conv_id"], "lost", NOW)
    promoted = ctx.repo.get_conversation(waiting[0]["conv_id"])  # oldest waiting
    assert (promoted["queue"], promoted["handler_exec_id"]) == ("exec", "E06")
    assert len(ctx.repo.waiting_for("BR")) == 3
    assert ctx.repo.exec_loads()["E06"] == 5  # never above capacity


def test_won_is_the_only_way_to_sold(ctx):
    assert build_report(ctx.repo, ctx.settings)["totals"]["sold"] == 0
    c = by_wa(ctx, "5215555502009")
    actions.close_conversation(ctx, c["conv_id"], "won", NOW)
    assert build_report(ctx.repo, ctx.settings)["totals"]["sold"] == 1
    assert ctx.repo.get_lead(c["lead_id"])["status"] == "converted"


def test_supervisor_reassigns_and_the_history_stays(ctx):
    c = by_wa(ctx, "573005554007")  # parked: unknown_code
    n_messages = len(ctx.repo.messages(c["conv_id"]))
    actions.reassign(ctx, c["conv_id"], "E04", NOW)
    after = ctx.repo.get_conversation(c["conv_id"])
    assert after["handler_exec_id"] == "E04"
    assert len(ctx.repo.messages(c["conv_id"])) == n_messages  # transcript untouched: it belongs to the company
    assert ctx.repo.get_lead(c["lead_id"])["owner_exec_id"] == "E04"


def test_reassign_to_a_departed_executive_is_refused(ctx):
    with pytest.raises(actions.ActionError):
        actions.reassign(ctx, by_wa(ctx, "573005554007")["conv_id"], "E07", NOW)


def test_a_chat_without_name_and_email_cannot_be_handed_to_an_executive(ctx):  # brief: handoff only for a complete lead
    incomplete = ctx.repo.conversations("lead_id IS NULL AND state != 'closed'")[0]
    with pytest.raises(actions.ActionError, match="no lead yet"):
        actions.reassign(ctx, incomplete["conv_id"], "E01", NOW)
    assert ctx.repo.get_conversation(incomplete["conv_id"])["handler_exec_id"] == incomplete["handler_exec_id"]


def test_supervisor_moves_the_oldest_waiting_chats(ctx):
    oldest = [c["conv_id"] for c in ctx.repo.waiting_of("E06", 10)]
    assert len(oldest) == 4  # the webinar's FIFO
    r = actions.move_waiting(ctx, "E06", "E05", 2, NOW)  # E05 is full: they join E05's line
    assert r == {"moved": 2, "now_chatting": 0, "waiting_for_target": 2, "other_market": 0}
    moved = [ctx.repo.get_conversation(c) for c in oldest[:2]]
    assert all((c["handler_exec_id"], c["queue"]) == ("E05", "exec_waiting") for c in moved)
    assert [c["conv_id"] for c in ctx.repo.waiting_of("E06", 10)] == oldest[2:]  # the newer two stay with E06


def test_moving_to_someone_with_a_free_slot_starts_the_chat(ctx):
    chat = ctx.repo.conversations("handler_exec_id = 'E01' AND queue = 'exec'")[0]
    actions.close_conversation(ctx, chat["conv_id"], "lost", NOW)  # nobody waits in MX: E01 keeps a free slot
    r = actions.move_waiting(ctx, "E06", "E01", 2, NOW)
    assert r == {"moved": 2, "now_chatting": 1, "waiting_for_target": 1, "other_market": 2}
    assert ctx.repo.exec_loads()["E01"] == 5  # never above capacity


@pytest.mark.parametrize("target", ["E06", "E07", "E99"])
def test_bulk_move_refuses_a_bad_target(ctx, target):
    with pytest.raises(actions.ActionError):
        actions.move_waiting(ctx, "E06", target, 1, NOW)


def test_report_shows_the_oldest_wait(ctx):
    e06 = next(e for e in build_report(ctx.repo, ctx.settings)["queues"]["executives"] if e["exec_id"] == "E06")
    assert e06["waiting"] == 4 and e06["oldest_waiting_at"] == ctx.repo.waiting_of("E06", 1)[0]["ready_at"]


def test_executive_leaves_and_nothing_is_lost(ctx):  # the brief's core pain
    owned_before = [c for c in ctx.repo.conversations("handler_exec_id = 'E08'")]
    result = actions.deactivate_executive(ctx, "E08", "2026-11-19", NOW)
    assert result["conversations_moved"] + result["sent_to_supervisor"] == len(owned_before)
    rep = build_report(ctx.repo, ctx.settings)
    assert rep["queues"]["unowned"] == 0
    assert not ctx.repo.sql("SELECT 1 FROM leads WHERE owner_exec_id = 'E08'")  # every lead has a new owner
    assert ctx.repo.exec_loads().get("E08", 0) == 0
    assert result["alliances_reassigned"] == 1  # A010 no longer belongs to the person who left
    assert next(a for a in ctx.repo.alliances() if a.alliance_id == "A010").owner_exec_id in {"E05", "E06"}


def test_executive_can_only_reply_on_their_own_chats(ctx):
    c = by_wa(ctx, "5215555502009")
    actions.exec_send_message(ctx, c["conv_id"], "E01", "Hola Beatriz, soy Mariana", NOW)
    assert ctx.repo.messages(c["conv_id"], role="exec")[0]["text"].startswith("Hola Beatriz")
    with pytest.raises(actions.ActionError):
        actions.exec_send_message(ctx, c["conv_id"], "E02", "intruder", NOW)


def test_sweep_parks_stalled_intakes_with_the_supervisor_instead_of_forgetting_them(ctx):
    intake_before = ctx.repo.sql("SELECT COUNT(*) n FROM conversations WHERE queue='ai_intake'")[0]["n"]
    assert intake_before == 31
    out = actions.sweep(ctx, "2026-11-18T23:00:00.000Z")  # >30 min after the webinar ended, < 7 days
    assert out["stalled_to_supervisor"] == 31
    assert ctx.repo.sql("SELECT COUNT(*) n FROM conversations WHERE queue='ai_intake'")[0]["n"] == 0
    assert build_report(ctx.repo, ctx.settings)["queues"]["unowned"] == 0


def test_sweep_expires_very_old_incomplete_conversations(ctx):
    out = actions.sweep(ctx, "2026-12-30T00:00:00.000Z")
    assert out["expired"] == 31


def test_report_totals_are_consistent(ctx):
    t = build_report(ctx.repo, ctx.settings)["totals"]
    assert t["scanned"] == 70 and t["leads"] == 39 and t["handed_off"] == 33 and t["waiting"] == 4


# ------------------------------------------------------------------------- HTTP
@pytest.fixture()
def client():
    repo = Repo(":memory:")
    app = create_app(Settings(), repo, FakeClient())
    with TestClient(app) as c:
        yield c


def event(n: int, text: str, ref: str | None = None) -> dict:
    return {"wa_message_id": f"w{n}", "event_id": f"e{n}", "from_wa_id": "5215555500001",
            "to_number": "525555500100", "sent_at": f"2026-11-17T10:00:{n:02d}.000Z",
            "received_at": f"2026-11-17T10:00:{n:02d}.500Z", "type": "text", "text": text, "referral_ref": ref}


def test_webhook_end_to_end_and_idempotent(client):
    batch = [event(1, "Hola! Código: ALTAVISTA", "W-ALTAVISTA"), event(2, "Me llamo Ana Prueba"),
             event(3, "Mi correo es ana.prueba@example.com")]
    r = client.post("/webhooks/whatsapp?wait=true", json=batch)
    assert r.status_code == 202 and [x["status"] for x in r.json()["results"]] == ["processed"] * 3
    again = client.post("/webhooks/whatsapp?wait=true", json=batch).json()
    assert [x["status"] for x in again["results"]] == ["duplicate"] * 3  # same wa_message_id: no-op
    convs = client.get("/api/conversations").json()
    assert len(convs) == 1 and convs[0]["queue"] == "exec" and convs[0]["handler_exec_id"] == "E01"


def test_webhook_rejects_garbage_but_tolerates_extra_fields(client):
    assert client.post("/webhooks/whatsapp", json={"hello": "world"}).status_code == 422
    ok = {**event(9, "hola"), "some_new_meta_field": {"x": 1}}
    assert client.post("/webhooks/whatsapp?wait=true", json=ok).status_code == 202


def test_simulator_and_funnel_endpoints(client):
    c = client.post("/api/simulate", json={"wa_id": "5215555500777", "to_number": "525555500100",
                                           "text": "Hola! Código: ALTAVISTA", "referral_ref": "D-ALTAVISTA"}).json()
    assert c["alliance_id"] == "A001" and c["source"] == "diffusion"
    assert [m["role"] for m in c["messages"]] == ["lead", "ai"]
    rows = client.get("/funnel?group_by=source").json()
    assert rows == [{"grp": "diffusion", "scanned": 1, "leads": 0, "new_leads": 0, "handed_off": 0, "waiting": 0, "sold": 0}]
    assert client.get("/funnel?group_by=nope").status_code == 400
    assert client.get("/").status_code == 200  # the dashboard page is served
