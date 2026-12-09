"""Identity matching is the riskiest logic: one wrong normalization = a duplicate lead or a wrong merge.
Cases are the real phones/emails in existing_leads.csv and webhook_events.jsonl."""

import csv
from pathlib import Path

import pytest

from leads_agent.core.emails import (
    find_valid_email,
    is_valid_email,
    looks_like_invalid_email,
    normalize_email,
)
from leads_agent.core.phones import normalize_phone, phone_country

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("+52 55 5550 1122", "525555501122"),
        ("0052 55 5550-2003", "525555502003"),  # international prefix 00
        ("+52-55-5550-1180", "525555501180"),
        ("+525555502007", "525555502007"),
        ("+57 300 555 0107", "573005550107"),
        ("+56 9 5550 0110", "56955500110"),
        ("+5511955530010", "5511955530010"),
        ("+55 11 95553-0050", "5511955530050"),
        ("+54 9 11 5550-7001", "5491155507001"),
        ("+51 955 550 010", "51955550010"),
    ],
)
def test_crm_formats_normalize(raw, expected):
    assert normalize_phone(raw) == expected


def test_whatsapp_mexican_mobile_matches_crm_number():
    # Héctor L-0008 (+52 55 5550 1122) writes from WhatsApp id 5215555501122.
    assert normalize_phone("5215555501122") == normalize_phone("+52 55 5550 1122")
    # Sofía L-0018 (+52-55-5550-1180) writes from 5215555501180.
    assert normalize_phone("5215555501180") == normalize_phone("+52-55-5550-1180")


def test_other_countries_are_untouched_by_the_mexico_rule():
    assert normalize_phone("573005550107") == "573005550107"
    assert normalize_phone("5511955530130") == "5511955530130"


def test_near_identical_phones_never_match():
    # evt_0050 writes from ...7002; the CRM has ...7001 (L-0120). Different people.
    assert normalize_phone("5491155507002") != normalize_phone("+54 9 11 5550-7001")


def test_garbage_is_none():
    assert normalize_phone("") is None
    assert normalize_phone(None) is None
    assert normalize_phone("123") is None


def test_every_existing_lead_phone_normalizes_and_is_unique():
    with (DATA / "existing_leads.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    phones = [normalize_phone(r["phone"]) for r in rows]
    assert all(phones)
    assert len(set(phones)) == len(phones)


def test_phone_country():
    assert phone_country("525555501122") == "MX"
    assert phone_country("5511955530130") == "BR"
    assert phone_country("573005550107") == "CO"
    assert phone_country("56955500110") == "CL"
    assert phone_country("51955550010") == "PE"
    assert phone_country("5491155507001") == "AR"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Carla.Mendoza@Example.com ", "carla.mendoza@example.com"),  # evt_0038
        ("  monica.benitez@example.com.", "monica.benitez@example.com"),
    ],
)
def test_email_normalization(raw, expected):
    assert normalize_email(raw) == expected


def test_email_without_tld_is_invalid():
    assert not is_valid_email("yolanda.ibarra@gmial")  # evt_0069
    assert looks_like_invalid_email("mi correo es yolanda.ibarra@gmial")
    assert find_valid_email("mi correo es yolanda.ibarra@gmial") is None


def test_last_valid_email_wins():
    text = "perdón, yolanda.ibarra@example.com"  # evt_0070 corrects evt_0069
    assert find_valid_email(text) == "yolanda.ibarra@example.com"
    assert find_valid_email("a@example.com y también b@example.com") == "b@example.com"


def test_email_inside_a_sentence():
    assert find_valid_email("bueno ya, soy Gonzalo Zapata. gonzalo.zapata@example.com") == "gonzalo.zapata@example.com"
