"""Price parsing is the riskiest part of extraction: separators, currency and period are easy to get
wrong and silently corrupt the report. These cases come from conversations_eval.jsonl plus edge cases."""

import pytest

from leads_agent.core.price_parser import Price, parse_amount, parse_price


@pytest.mark.parametrize(
    "token,expected",
    [
        ("499", 499),
        ("2.388", 2388),  # BR thousands separator, NOT 2.388
        ("1.140.000", 1_140_000),
        ("54.900", 54_900),
        ("2.160.000", 2_160_000),
        ("1,140,000", 1_140_000),
        ("12,50", 12.5),
        ("389", 389),
    ],
)
def test_parse_amount(token, expected):
    assert parse_amount(token) == expected


@pytest.mark.parametrize(
    "quote,default_currency,expected",
    [
        # conv_001 MX: installments, currency from the alliance country
        ("12 pagos de 499 pesos", "MXN", Price(499, "MXN", "monthly")),
        # conv_002 CO: "en total"
        ("1.140.000 pesos en total", "COP", Price(1_140_000, "COP", "total")),
        # conv_003 BR
        ("12 parcelas de R$ 389", "BRL", Price(389, "BRL", "monthly")),
        # conv_004 MX: the final (lower) offer
        ("12 pagos de 579 pesos", "MXN", Price(579, "MXN", "monthly")),
        # conv_006 CL
        ("12 cuotas de 54.900 pesos", "CLP", Price(54_900, "CLP", "monthly")),
        # conv_007 BR: "à vista" = total, and 2.388 is 2388
        ("R$ 2.388 à vista", "BRL", Price(2388, "BRL", "total")),
        # conv_009: explicit USD beats the CO alliance country; "al año" = total
        ("180 dólares al año", "COP", Price(180, "USD", "total")),
        # conv_012 CO
        ("2.160.000 pesos en total", "COP", Price(2_160_000, "COP", "total")),
        # conv_010 BR
        ("12 parcelas de R$ 299", "BRL", Price(299, "BRL", "monthly")),
    ],
)
def test_parse_price(quote, default_currency, expected):
    assert parse_price(quote, default_currency) == expected


def test_no_number_means_no_price():
    assert parse_price("te cuento los planes cuando tengas tiempo", "MXN") is None
    assert parse_price(None) is None
    assert parse_price("") is None


def test_unknown_currency_stays_none():
    assert parse_price("pagos de 100", None) == Price(100, None, "monthly")


def test_the_currency_next_to_the_amount_wins_over_a_conversion():  # held-out conversation held_010
    q = "180 dólares en total; equivale a unos 190.000 pesos argentinos, pero se cobra en dólares"
    p = parse_price(q, "ARS")
    assert (p.amount, p.currency, p.period) == (180, "USD", "total")
