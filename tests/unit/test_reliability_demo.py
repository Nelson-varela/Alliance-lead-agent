"""The 'Run reliability checks' button proves the rules on the live CRM, and can be pressed again."""

from pathlib import Path

from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.store.repo import Repo

DATA = Path(__file__).resolve().parents[2] / "data"


def test_all_checks_pass_with_and_without_the_sample_file_and_twice(tmp_path):
    settings = Settings(_env_file=None, llm_mode="fake", db_path=tmp_path / "crm.db", data_dir=DATA)
    with TestClient(create_app(settings, repo=Repo(settings.db_path), llm=FakeClient())) as client:
        first = client.post("/api/demo/reliability").json()
        assert first["passed"], first
        client.post("/api/replay")
        second = client.post("/api/demo/reliability").json()
        assert second["passed"], second
        assert "Replayed the sample file: 0 processed, 147 duplicates" in second["checks"][2]["evidence"]
        a, b = second["checks"][1]["conv_ids"]
        assert a != b
        assert client.get(f"/api/conversations/{a}").json()["lead_id"] == client.get(f"/api/conversations/{b}").json()["lead_id"]
