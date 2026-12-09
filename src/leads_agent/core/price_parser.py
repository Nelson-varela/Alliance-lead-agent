"""Turn a quoted price ("12 pagos de 499 pesos", "R$ 2.388 à vista") into amount / currency / period.

Why code and not the LLM: LLMs mis-read "2.388" (thousands separator) and "760.000 pesos colombianos"
(a conversion, not the price). The LLM only quotes the final offer; this module does the numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from leads_agent.core.text import fold

COUNTRY_CURRENCY = {"MX": "MXN", "CO": "COP", "PE": "PEN", "CL": "CLP", "AR": "ARS", "BR": "BRL"}

# Explicit markers beat the alliance country. Order matters: most specific first.
_CURRENCY_MARKERS: list[tuple[str, str]] = [
    ("pesos mexicanos", "MXN"),
    ("pesos colombianos", "COP"),
    ("pesos chilenos", "CLP"),
    ("pesos argentinos", "ARS"),
    ("soles", "PEN"),
    ("r$", "BRL"),
    ("reais", "BRL"),
    ("real ", "BRL"),
    ("us$", "USD"),
    ("usd", "USD"),
    ("dolar", "USD"),  # "dólares" after fold()
    ("dollar", "USD"),
    ("mxn", "MXN"),
    ("cop", "COP"),
    ("clp", "CLP"),
    ("brl", "BRL"),
]

_MONTHLY = re.compile(r"\b(pagos?|parcelas?|cuotas?|mensual\w*|por mes|al mes|/mes|ao mes|por mes|mes)\b")
_TOTAL = re.compile(r"\b(en total|total|a vista|pago unico|al ano|por ano|anual|ao ano|de contado)\b")
_NUMBER = re.compile(r"\d[\d.,]*\d|\d")
# A number directly followed by these words is an installment count ("12 pagos de ..."), not a price.
_COUNT = re.compile(r"^\d+\s*(pagos?|parcelas?|cuotas?|meses|mes|months?)\b")


@dataclass(frozen=True)
class Price:
    amount: float
    currency: str | None
    period: str  # "monthly" | "total"


def parse_amount(token: str) -> float | None:
    """'1.140.000' -> 1140000, '2.388' -> 2388, '54.900' -> 54900, '499' -> 499, '12,50' -> 12.5."""
    token = token.strip(".,")
    if not token:
        return None
    # Thousands groups: 1.140.000 / 1,140,000 / 2.388
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
        return float(re.sub(r"[.,]", "", token))
    # Decimal part with 1-2 digits: 12,50 / 499.5
    m = re.fullmatch(r"(\d+)[.,](\d{1,2})", token)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    if token.isdigit():
        return float(token)
    return None


def detect_currency(quote: str, default_currency: str | None, near: tuple[int, int] | None = None) -> str | None:
    """Currency of the price. With several markers ("180 dolares ... equivale a 190.000 pesos argentinos") the one
    CLOSEST to the chosen amount wins: that is the currency actually charged, the other is a conversion."""
    q = fold(quote)
    hits: list[tuple[int, str]] = []  # (distance to the amount, code)
    for marker, code in _CURRENCY_MARKERS:
        start = q.find(marker)
        while start != -1:
            end = start + len(marker)
            if near is None:
                dist = start
            else:
                dist = max(near[0] - end, start - near[1], 0)
            hits.append((dist, code))
            start = q.find(marker, start + 1)
    return min(hits, key=lambda h: h[0])[1] if hits else default_currency


def detect_period(quote: str) -> str:
    q = fold(quote)
    if _TOTAL.search(q):
        return "total"
    if _MONTHLY.search(q):
        return "monthly"
    return "total"


def parse_price(quote: str | None, default_currency: str | None = None) -> Price | None:
    """Pick the price amount out of a quote: the first number that is not an installment count.

    "12 pagos de 499 pesos" -> 499 (12 is how many payments, not the price).
    The LLM is told to quote only the final offer, so there is normally one price in the quote.
    """
    if not quote:
        return None
    amount: float | None = None
    span: tuple[int, int] = (0, 0)
    for m in _NUMBER.finditer(quote):
        value = parse_amount(m.group(0))
        if value is None:
            continue
        tail = fold(quote[m.start():])
        if _COUNT.match(tail):
            continue
        amount, span = value, m.span()
        break
    if amount is None:
        return None
    return Price(
        amount=amount,
        currency=detect_currency(quote, default_currency, span),
        period=detect_period(quote),
    )
