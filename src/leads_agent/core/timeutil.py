"""Timestamp arithmetic on ISO-8601 strings. Pure: no clock is read here."""

from __future__ import annotations

from datetime import datetime


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def gap_seconds(later: str, earlier: str | None) -> float:
    """Seconds from `earlier` to `later`; infinite when there is no earlier moment."""
    return (parse_iso(later) - parse_iso(earlier)).total_seconds() if earlier else float("inf")
