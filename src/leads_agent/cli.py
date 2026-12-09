"""Command line entry point: `uv run leads <command>`.

This is the only layer allowed to read the wall clock (for report file names)."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import typer

from leads_agent.config import ROOT, get_settings
from leads_agent.evaluation import evaluate, to_markdown
from leads_agent.llm.client import build_client
from leads_agent.service.actions import sweep as run_sweep
from leads_agent.service.funnel import build_report, render_text
from leads_agent.service.process_event import Ctx
from leads_agent.service.replay import load_events
from leads_agent.service.replay import replay as run_replay
from leads_agent.store.repo import Repo
from leads_agent.store.repo import seed as run_seed

# Windows consoles default to cp1252 and choke on accents / symbols in reports.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _ctx() -> Ctx:
    s = get_settings()
    return Ctx(Repo(s.db_path), build_client(s), s)


@app.command("seed")
def seed_cmd() -> None:
    """Load alliances, executives, business numbers and the 30 existing CRM leads (idempotent)."""
    ctx = _ctx()
    typer.echo(run_seed(ctx.repo, ctx.settings.data_dir))


@app.command("replay")
def replay_cmd(
    file: Path = typer.Option(None, "--file", help="default: data/webhook_events.jsonl"),
    fresh: bool = typer.Option(False, "--fresh", help="delete the database first"),
) -> None:
    """Replay the webhook file through the intake. Running it twice leaves the same state."""
    s = get_settings()
    if fresh and Path(s.db_path).exists():
        Path(s.db_path).unlink()
    ctx = _ctx()
    run_seed(ctx.repo, s.data_dir)
    events = load_events(file or s.data_dir / "webhook_events.jsonl")
    typer.echo(asyncio.run(run_replay(ctx, events)))


@app.command("report")
def report_cmd(as_json: bool = typer.Option(False, "--json")) -> None:
    """Funnel by stage / alliance / executive / QR source, queues, loads, timings and cost."""
    ctx = _ctx()
    rep = build_report(ctx.repo, ctx.settings)
    typer.echo(json.dumps(rep, ensure_ascii=False, indent=1) if as_json else render_text(rep))


@app.command("sweep")
def sweep_cmd(as_of: str = typer.Option(..., "--as-of", help="ISO time, e.g. 2026-11-18T20:00:00Z")) -> None:
    """Time-based rules with an explicit clock: stalled intakes go to the supervisor, old ones expire."""
    typer.echo(run_sweep(_ctx(), as_of))


@app.command("serve")
def serve_cmd(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Start the webhook + dashboard + chat simulator at http://127.0.0.1:8000"""
    import uvicorn

    uvicorn.run("leads_agent.api.app:create_app", factory=True, host=host, port=port)


@app.command("eval")
def eval_cmd(
    file: Path = typer.Option(..., "--file", help="JSONL of conversations; `expected` is optional"),
    runs: int = typer.Option(1, "--runs", min=1, help="repeat to measure LLM variance"),
    out_dir: Path = typer.Option(ROOT / "eval" / "results", "--out"),
) -> None:
    """Run the extraction on a JSONL file and write eval/results/<timestamp>.md|json."""
    settings = get_settings()
    if settings.llm_mode == "fake" or (settings.llm_mode == "recorded" and not settings.recordings_path.exists()):
        typer.echo("leads eval needs a model: copy .env.example to .env and set LEADS_LLM_MODE=live and "
                   "LEADS_LLM_API_KEY. Saved results of earlier runs are in eval/reported/.", err=True)
        raise typer.Exit(2)
    report = asyncio.run(evaluate(build_client(settings), file, settings, runs=runs))
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (out_dir / f"{stamp}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
    md = to_markdown(report)
    (out_dir / f"{stamp}.md").write_text(md, "utf-8")
    typer.echo(md)


if __name__ == "__main__":
    app()
