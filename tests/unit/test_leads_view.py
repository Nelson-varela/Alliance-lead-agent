"""The Leads tab: every lead once, with phones, owner, status and its latest conversation."""

from pathlib import Path

from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.store.repo import Repo

DATA = Path(__file__).resolve().parents[2] / "data"


def test_leads_list_after_the_replay(tmp_path):
    settings = Settings(_env_file=None, llm_mode="fake", db_path=tmp_path / "crm.db", data_dir=DATA)
    with TestClient(create_app(settings, repo=Repo(settings.db_path), llm=FakeClient())) as client:
        client.post("/api/replay")
        leads = client.get("/api/leads").json()
    by_id = {lead["lead_id"]: lead for lead in leads}
    assert len(by_id) == len(leads)  # one row per lead
    assert sum(lead["origin"] == "historical" for lead in leads) == 30
    assert sum(lead["origin"] == "agent" for lead in leads) == 35  # the funnel's "new" column
    carla = by_id["L-0009"]  # A6: same person, new phone -> one lead with both phones and her new chat
    assert carla["conversations"] == 1 and carla["phones"].count(",") == 1 and carla["last_conv"]
    assert leads[0]["origin"] == "agent"  # newest agent leads first
