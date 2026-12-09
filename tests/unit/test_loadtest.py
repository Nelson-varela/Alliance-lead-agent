"""The webinar workload button: the events it generates and the run itself (small, with no model delay)."""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.service.loadtest import person_events, summarize_times
from leads_agent.store.repo import Repo

DATA = Path(__file__).resolve().parents[2] / "data"


def test_a_person_sends_greeting_name_and_email_in_order():
    ev = person_events(7, market="BR", language="pt", to_number="551155500200", referral_ref="W-X",
                       start="2026-11-18T18:00:00.000Z")
    assert [e["referral_ref"] for e in ev] == ["W-X", None, None]  # only the first message carries the QR
    assert ev[2]["text"].endswith("@example.com")  # fictional address: nobody real
    sent = [e["sent_at"] for e in ev]
    assert sent == sorted(sent) and len(set(sent)) == 3
    assert len({e["wa_message_id"] for e in ev}) == 3


def test_people_never_share_a_phone_or_an_email():
    many = [person_events(i, market="MX", language="es", to_number="n", referral_ref="W", start="2026-11-18T18:00:00Z")
            for i in range(500)]
    assert len({e[0]["from_wa_id"] for e in many}) == 500
    assert len({e[2]["text"] for e in many}) == 500


def test_summary_counts_the_replies_inside_a_minute():
    s = summarize_times([1.0, 2.0, 59.0, 61.0])
    assert s["under_60s"] == 3 and s["max_s"] == 61.0 and s["people"] == 4


def _run_burst(client, **body):
    assert client.post("/api/loadtest", json={"model_latency_s": 0, **body}).status_code == 202
    for _ in range(200):
        state = client.get("/api/loadtest").json()
        if state["status"] != "running":
            return state
        time.sleep(0.05)
    raise AssertionError("load test did not finish")


def _app(tmp_path):
    settings = Settings(_env_file=None, llm_mode="fake", db_path=tmp_path / "crm.db", data_dir=DATA)
    repo = Repo(settings.db_path)
    return repo, TestClient(create_app(settings, repo=repo, llm=FakeClient()))


def test_burst_on_a_throwaway_database_leaves_the_crm_alone(tmp_path):
    repo, app = _app(tmp_path)
    with app as client:
        assert client.get("/api/loadtest").json() == {"status": "idle"}
        state = _run_burst(client, people=30, save_to_crm=False)
        assert state["status"] == "done" and state["errors"] == 0
        assert state["first_reply"]["under_60s"] == 30
        assert state["stored"]["conversations"] == 30 and state["stored"]["leads"] == 30
    assert not repo.funnel_totals()["scanned"]


def test_burst_saved_in_the_crm_can_be_checked_and_a_second_run_brings_new_people(tmp_path):
    repo, app = _app(tmp_path)
    with app as client:
        first = _run_burst(client, people=20)
        assert first["stored"]["conversations"] == 20 and first["unowned"] == 0
        report = client.get("/api/report").json()
        assert report["totals"]["scanned"] == 20 and report["totals"]["leads"] == 20
        assert client.get(f"/api/conversations/{first['stored']['first_conv']}").json()["alliance_id"] == "A009"
        second = _run_burst(client, people=20)
        assert second["stored"]["conversations"] == 20  # new people, not 20 duplicates
        assert client.get("/api/report").json()["totals"]["scanned"] == 40
