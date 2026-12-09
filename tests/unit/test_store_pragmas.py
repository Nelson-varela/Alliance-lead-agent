"""A file database must use WAL: with one fsync per write a webinar burst (500 people at once) took ~70 s
to process; with WAL the same burst finishes in seconds."""

from leads_agent.store.repo import Repo


def test_file_database_uses_wal(tmp_path):
    repo = Repo(tmp_path / "crm.db")
    assert repo.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_memory_database_still_opens():
    assert Repo(":memory:").db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
