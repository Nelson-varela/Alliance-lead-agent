"""Replay a webhook JSONL through the same `process_event` the live webhook uses."""

from __future__ import annotations

import json
from pathlib import Path

from leads_agent.service.process_event import Ctx, process_event


def load_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


async def replay(ctx: Ctx, events: list[dict]) -> dict[str, int]:
    """Events are processed in the order given (the file is sorted by received_at, as delivered)."""
    stats = {"processed": 0, "duplicate": 0}
    for ev in events:
        stats[(await process_event(ctx, ev)).status] += 1
    return stats
