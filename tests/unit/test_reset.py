"""The 'Delete all data' button: back to a freshly installed CRM, whatever happened before."""

from pathlib import Path

from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.store.repo import Repo

DATA = Path(__file__).resolve().parents[2] / "data"


def snapshot(repo: Repo) -> dict:
    return {t: [tuple(r) for r in repo.sql(f"SELECT * FROM {t} ORDER BY 1")] for t in Repo.ALL_TABLES}


def test_reset_returns_to_a_fresh_install(tmp_path):
    fresh = Repo(":memory:")
    settings = Settings(_env_file=None, llm_mode="fake", db_path=tmp_path / "crm.db", data_dir=DATA)
    with TestClient(create_app(settings, repo=fresh, llm=FakeClient())):
        pass
    expected = snapshot(fresh)

    repo = Repo(settings.db_path)
    with TestClient(create_app(settings, repo=repo, llm=FakeClient())) as client:
        assert client.post("/api/replay").json()["processed"] > 0
        assert client.post("/api/executives/E06/deactivate", json={}).status_code == 200  # changes owners too
        assert client.post("/api/reset").status_code == 200
        assert snapshot(repo) == expected
        assert client.get("/api/report").json()["totals"]["scanned"] == 0
        assert client.post("/api/replay").json()["processed"] == 146  # nothing left that would count as a duplicate
