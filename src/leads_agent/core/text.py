"""Tiny text helpers shared by the pure rules."""

from __future__ import annotations

import re
import unicodedata

_WS = re.compile(r"\s+")


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def fold(s: str) -> str:
    """Lowercase, accent-free, single-spaced. Used to compare names, codes and quotes."""
    return _WS.sub(" ", strip_accents(s).lower()).strip()
