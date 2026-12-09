"""Phone normalization. Matching is EXACT after normalization — never fuzzy (DECISIONS A4/A5).

Canonical form = E.164 digits without '+'. Two real-world quirks in the dataset:
- the CRM stores phones "the way people typed them": '+52 55 5550 1122', '0052 55 5550-2003', '+525555502007'
- WhatsApp gives Mexican mobiles as 521 + 10 digits, while the CRM has 52 + 10 digits.
"""

from __future__ import annotations

import re

# Longest prefix first. Only what the dataset's markets need.
_COUNTRY_PREFIX = [("52", "MX"), ("55", "BR"), ("57", "CO"), ("51", "PE"), ("56", "CL"), ("54", "AR"), ("1", "US")]


def normalize_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00"):  # international dialling prefix: 0052... -> 52...
        digits = digits[2:]
    if len(digits) < 8:
        return None
    # Mexico: WhatsApp inserts a '1' after the country code for mobiles (521 + 10 digits = 13).
    if digits.startswith("521") and len(digits) == 13:
        digits = "52" + digits[3:]
    return digits


def phone_country(normalized: str | None) -> str | None:
    if not normalized:
        return None
    for prefix, country in _COUNTRY_PREFIX:
        if normalized.startswith(prefix):
            return country
    return None
