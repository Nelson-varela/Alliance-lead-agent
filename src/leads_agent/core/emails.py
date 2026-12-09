"""Email normalization and validation. The email is the identity key of a lead (DECISIONS A6)."""

from __future__ import annotations

import re

# Requires a dot-separated domain with a TLD of 2+ letters, so 'yolanda.ibarra@gmial' is rejected.
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
# Anything that looks like an attempt at an email, valid or not (used to say "that email looks wrong").
_EMAIL_ATTEMPT = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+")


def normalize_email(raw: str | None) -> str | None:
    if not raw:
        return None
    return raw.strip().strip(".,;:()<>").lower() or None


def find_valid_email(text: str) -> str | None:
    """Last valid email in the text, normalized (the last one wins: people correct themselves)."""
    found = _EMAIL.findall(text)
    return normalize_email(found[-1]) if found else None


def looks_like_invalid_email(text: str) -> bool:
    """True if the text has an '@' attempt but no valid email."""
    return bool(_EMAIL_ATTEMPT.search(text)) and not _EMAIL.search(text)


def is_valid_email(raw: str | None) -> bool:
    e = normalize_email(raw)
    return bool(e and _EMAIL.fullmatch(e))
