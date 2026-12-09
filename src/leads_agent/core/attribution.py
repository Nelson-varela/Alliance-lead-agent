"""Which alliance does this conversation belong to? Pure function over all the evidence (DECISIONS D7).

Precedence (first hit wins):
  1. QR referral_ref                       -> webinar / diffusion      (most reliable: machine-written)
  2. exact code, typed by the lead         -> typed
  3. company name + phone-country match    -> company (unverified)
  4. fuzzy code (typo), single candidate   -> typed (unverified)
  5. the previous lead's alliance          -> prior
A fresh signal (1-4) always beats the previous lead's alliance (5): Sofía moved companies (assumption A13).
"""

from __future__ import annotations

import difflib
import re

from leads_agent.core.models import Alliance, Attribution
from leads_agent.core.phones import phone_country
from leads_agent.core.text import fold

# "código: ALTAVSTA", "codigo XYZ123", "code ABC". The comma case ("el código, eso fue...") must not match.
_ANCHORED = re.compile(r"(?:c[oó]digo|code)\s*[:\-]?\s*([A-Za-zÑñ0-9]{3,})", re.IGNORECASE)
_UPPER_TOKEN = re.compile(r"\b[A-ZÑ0-9]{4,}\b")
_FUZZY_MIN_RATIO = 0.85
_FUZZY_MARGIN = 0.05


def _by_referral(ref: str | None, alliances: list[Alliance]) -> Attribution | None:
    if not ref:
        return None
    for a in alliances:
        if ref == a.qr_webinar_ref:
            return Attribution(a.alliance_id, "webinar", "referral")
        if ref == a.qr_diffusion_ref:
            return Attribution(a.alliance_id, "diffusion", "referral")
    return None


def _candidate_codes(texts: list[str]) -> list[str]:
    """Codes the lead typed, latest message first. Anchored mentions plus UPPERCASE tokens."""
    out: list[str] = []
    for text in reversed(texts):
        out += [fold(m).upper() for m in _ANCHORED.findall(text)]
        out += [fold(m).upper() for m in _UPPER_TOKEN.findall(text)]
    return out


def _by_exact_code(codes: list[str], alliances: list[Alliance]) -> Attribution | None:
    by_code = {fold(a.code).upper(): a for a in alliances}
    for c in codes:
        if c in by_code:
            return Attribution(by_code[c].alliance_id, "typed", "exact_code")
    return None


def _by_company(texts: list[str], lead_phone: str | None, alliances: list[Alliance]) -> Attribution | None:
    """Company name in the text, accepted only if the phone's country matches the alliance's country."""
    country = phone_country(lead_phone)
    haystack = " " + fold(" ".join(texts)) + " "
    for a in alliances:
        if f" {fold(a.company_name)} " in haystack and (country is None or country == a.country):
            return Attribution(a.alliance_id, "company", "company_name", verified=False)
    return None


def _by_fuzzy_code(anchored: list[str], alliances: list[Alliance]) -> Attribution | None:
    """Typo tolerance for codes the lead typed after the word 'código'. Needs one clear winner."""
    codes = {fold(a.code).upper(): a for a in alliances}
    for token in anchored:
        scored = sorted(
            ((difflib.SequenceMatcher(None, token, c).ratio(), c) for c in codes), reverse=True
        )
        best = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0.0
        if best[0] >= _FUZZY_MIN_RATIO and best[0] - runner_up >= _FUZZY_MARGIN:
            return Attribution(codes[best[1]].alliance_id, "typed", "fuzzy_code", verified=False)
    return None


def resolve_alliance(
    *,
    referral_refs: list[str],
    lead_texts: list[str],
    lead_phone: str | None,
    alliances: list[Alliance],
    prior_alliance_id: str | None = None,
) -> Attribution:
    """`lead_texts` must be in sent_at order (oldest first). `referral_refs` likewise."""
    for ref in reversed(referral_refs):  # latest QR scan wins
        hit = _by_referral(ref, alliances)
        if hit:
            return hit

    codes = _candidate_codes(lead_texts)
    hit = _by_exact_code(codes, alliances)
    if hit:
        return hit

    hit = _by_company(lead_texts, lead_phone, alliances)
    if hit:
        return hit

    anchored = [fold(m).upper() for t in reversed(lead_texts) for m in _ANCHORED.findall(t)]
    hit = _by_fuzzy_code(anchored, alliances)
    if hit:
        return hit

    if prior_alliance_id:
        return Attribution(prior_alliance_id, "prior", "prior_lead")

    return Attribution(None, unknown_code=anchored[0] if anchored else None)
