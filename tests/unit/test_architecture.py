"""The architecture rules the README promises, checked by the machine instead of by memory."""

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "leads_agent"
FILES = sorted(SRC.rglob("*.py"))

# which internal packages each layer may import (dependencies only point "down")
ALLOWED = {
    "core": {"core"},
    "llm": {"llm", "core", "config"},
    "store": {"store", "core"},
    "service": {"service", "core", "llm", "store", "config"},
}
SQL = re.compile(r"\b(SELECT\s.+\sFROM|INSERT\s+(OR\s+\w+\s+)?INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b")
RAW_ACCESS = re.compile(r"\.sql\(|\.db\.|\.conversations\(\s*[\"']")


def imports(path: Path) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
        elif isinstance(node, ast.Import):
            found += [a.name for a in node.names]
    return found


def rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


@pytest.mark.parametrize("path", [f for f in FILES if rel(f).split("/")[0] in ALLOWED], ids=rel)
def test_dependencies_only_point_down(path):
    layer = rel(path).split("/")[0]
    used = {m.split(".")[1] for m in imports(path) if m.startswith("leads_agent.")}
    assert used <= ALLOWED[layer], f"{layer}/ must not import {used - ALLOWED[layer]}"


@pytest.mark.parametrize("path", [f for f in FILES if rel(f).startswith("core/")], ids=rel)
def test_core_is_pure(path):
    forbidden = {"sqlite3", "fastapi", "openai", "httpx", "asyncio", "os", "pathlib", "requests"}
    assert not forbidden & {m.split(".")[0] for m in imports(path)}


@pytest.mark.parametrize("path", [f for f in FILES if not rel(f).startswith("store/")], ids=rel)
def test_sql_and_sqlite_live_only_in_store(path):
    text = path.read_text("utf-8")
    assert "sqlite3" not in imports(path)
    assert not SQL.search(text), "SQL belongs in store/"
    assert not RAW_ACCESS.search(text), "use a named Repo method instead of raw SQL access"


@pytest.mark.parametrize("path", [f for f in FILES if not rel(f).startswith(("api/", "cli"))], ids=rel)
def test_business_logic_never_reads_the_wall_clock(path):
    assert not re.search(r"datetime\.now|utcnow\(|\btime\.time\(", path.read_text("utf-8"))


def test_no_module_imports_another_modules_private_names():
    offenders = []
    for path in FILES:
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("leads_agent"):
                offenders += [f"{rel(path)}: {a.name}" for a in node.names if a.name.startswith("_")]
    assert offenders == []
