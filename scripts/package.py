"""Build the delivery zip: `python scripts/package.py` -> dist/agent-leads.zip

Leaves out everything that must not be delivered: secrets (.env), local databases, virtualenv and caches,
generated eval results, the duplicate copy of the dataset in docs/, and the private study guide.
Fails loudly if a secret-looking file or an API key pattern slips in.
"""

from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "agent-leads.zip"

SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", ".ruff_cache", ".git", "dist", ".claude", ".idea", ".vscode"}
SKIP_SUFFIXES = {".db", ".db-journal", ".db-wal", ".db-shm", ".pyc", ".egg-info"}
SKIP_FILES = {".env"}
SKIP_PATHS = (
    "docs/Alianzas test - candidate dataset",  # same files already live in data/
    "docs/GUIA_ESTUDIO.md",  # personal study notes, not part of the delivery
    "eval/results/",  # generated reports
)
KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9][A-Za-z0-9._\-]{20,}")


def wanted(path: Path) -> bool:
    rel = path.relative_to(ROOT).as_posix()
    if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
        return False
    if path.name in SKIP_FILES or path.suffix in SKIP_SUFFIXES or path.name.endswith(".egg-info"):
        return False
    return not any(rel.startswith(p) for p in SKIP_PATHS)


def main() -> int:
    files = sorted(p for p in ROOT.rglob("*") if p.is_file() and wanted(p))
    leaks = []
    for p in files:
        if p.suffix in {".py", ".md", ".txt", ".toml", ".json", ".jsonl", ".csv", ".html", ".example", ".sql", ".yml"} or p.name.startswith(".env"):
            if KEY_PATTERN.search(p.read_text("utf-8", errors="ignore")):
                leaks.append(p.relative_to(ROOT).as_posix())
    if leaks:
        print("REFUSING to package: API-key-looking text found in:", *leaks, sep="\n  ")
        return 1
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, Path("agent-leads") / p.relative_to(ROOT))
    print(f"{len(files)} files -> {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
