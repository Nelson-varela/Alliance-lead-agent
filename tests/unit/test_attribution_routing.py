"""Attribution (A8-A14) and routing (D5/D6/D8) on the real alliances / executives of the dataset."""

import csv
from pathlib import Path

import pytest

from leads_agent.core.attribution import resolve_alliance
from leads_agent.core.models import Alliance, Executive
from leads_agent.core.routing import choose_handler

DATA = Path(__file__).resolve().parents[2] / "data"


def _load_alliances() -> list[Alliance]:
    with (DATA / "alliances.csv").open(encoding="utf-8") as f:
        return [Alliance(**r) for r in csv.DictReader(f)]


def _load_execs() -> dict[str, Executive]:
    with (DATA / "executives.csv").open(encoding="utf-8") as f:
        return {
            r["exec_id"]: Executive(
                r["exec_id"], r["name"], r["market"], r["active"] == "true", int(r["max_concurrent_chats"])
            )
            for r in csv.DictReader(f)
        }


ALLIANCES = _load_alliances()
EXECS = _load_execs()


def attrib(texts=(), refs=(), phone=None, prior=None):
    return resolve_alliance(
        referral_refs=list(refs), lead_texts=list(texts), lead_phone=phone,
        alliances=ALLIANCES, prior_alliance_id=prior,
    )


# ---------------------------------------------------------------- attribution
def test_referral_identifies_alliance_and_qr_type():
    a = attrib(["Hola! Código: ALTAVISTA"], refs=["W-ALTAVISTA"])
    assert (a.alliance_id, a.source, a.method) == ("A001", "webinar", "referral")
    b = attrib(refs=["D-ANDINA"])
    assert (b.alliance_id, b.source) == ("A004", "diffusion")


def test_exact_code_typed_without_qr():
    a = attrib(["Hola, quiero info. Código: ALTAVISTA"])
    assert (a.alliance_id, a.source, a.method) == ("A001", "typed", "exact_code")


def test_typo_code_is_fuzzy_but_a_later_exact_code_wins():  # A8: evt_0011 -> evt_0012
    only_typo = attrib(["Hola, quiero info del curso. Código: ALTAVSTA"])
    assert (only_typo.alliance_id, only_typo.method, only_typo.verified) == ("A001", "fuzzy_code", False)
    corrected = attrib(["Hola, quiero info del curso. Código: ALTAVSTA", "perdón, es ALTAVISTA"])
    assert (corrected.alliance_id, corrected.method, corrected.verified) == ("A001", "exact_code", True)


def test_accent_in_code_is_ignored():
    assert attrib(["código NORTEÑA"]).alliance_id == "A003"


def test_unknown_code_is_reported_not_guessed():  # A9: evt_0021-0023
    a = attrib(["buenas tardes, me dieron el codigo XYZ123 para el curso",
                "no sé cuál es el código, eso fue lo que me pasaron"])
    assert a.alliance_id is None and a.unknown_code == "XYZ123"


def test_company_name_needs_country_corroboration():  # A10: evt_0028
    text = ["no tengo código, trabajo en el Banco Pacifico Sur"]
    ok = attrib(text, phone="51955550050")  # Peruvian number
    assert (ok.alliance_id, ok.method, ok.verified) == ("A005", "company_name", False)
    wrong_country = attrib(text, phone="5215555500000")  # Mexican number claims a Peruvian bank
    assert wrong_country.alliance_id is None


def test_plain_words_do_not_match_codes():
    # 'horizonte' / 'valle' are ordinary words; only anchored or UPPERCASE tokens count.
    assert attrib(["me gusta el horizonte del valle"]).alliance_id is None


def test_new_signal_beats_prior_lead_alliance():  # A13: Sofía was A002, scans W-NORTENA
    a = attrib(["Hola, quiero información. Código: NORTENA"], refs=["W-NORTENA"], prior="A002")
    assert (a.alliance_id, a.source) == ("A003", "webinar")


def test_prior_alliance_is_the_last_resort():  # A14: Paola writes with no code
    a = attrib(["Hola, quiero comprar otro curso, esta vez para mi esposo"], prior="A006")
    assert (a.alliance_id, a.source, a.method) == ("A006", "prior", "prior_lead")


def test_cross_market_code_wins_over_number():  # A12: BR person, MX business number, RIOCLARO
    a = attrib(["Olá, quero informações sobre os cursos de inglês. Código: RIOCLARO"], phone="5511955530080")
    assert a.alliance_id == "A010"
    assert next(x for x in ALLIANCES if x.alliance_id == "A010").owner_exec_id == "E08"


# -------------------------------------------------------------------- routing
def alliance(aid: str) -> Alliance:
    return next(a for a in ALLIANCES if a.alliance_id == aid)


def test_owner_with_a_free_slot_gets_the_chat():
    d = choose_handler(alliance("A001"), EXECS, {"E01": 2})
    assert (d.queue, d.handler_exec_id, d.reason) == ("exec", "E01", "owner")


def test_full_owner_overflows_to_least_loaded_same_market():  # A21/A22
    d = choose_handler(alliance("A009"), EXECS, {"E06": 5, "E05": 4, "E08": 3})
    assert (d.queue, d.handler_exec_id, d.overflowed) == ("exec", "E05", True)


def test_everyone_full_waits_in_owner_fifo_and_owner_stays_accountable():
    d = choose_handler(alliance("A009"), EXECS, {"E06": 5, "E05": 5, "E08": 3})
    assert (d.queue, d.handler_exec_id, d.reason) == ("exec_waiting", "E06", "capacity")


def test_overflow_can_be_switched_off():
    d = choose_handler(alliance("A009"), EXECS, {"E06": 5, "E05": 0}, overflow_enabled=False)
    assert d.queue == "exec_waiting"


def test_overflow_never_crosses_markets():
    # A001 is MX (E01, E02). Fill both: LATAM/BR executives with free slots must not take it.
    d = choose_handler(alliance("A001"), EXECS, {"E01": 5, "E02": 5})
    assert d.queue == "exec_waiting"


def test_hot_known_customer_skips_the_capacity_check():  # A15: Héctor
    d = choose_handler(alliance("A001"), EXECS, {"E01": 5}, hot=True)
    assert (d.queue, d.handler_exec_id) == ("exec", "E01")


@pytest.mark.parametrize("aid,reason", [("A011", "alliance_ended"), ("A012", "alliance_paused")])
def test_ended_or_paused_alliance_goes_to_supervisor(aid, reason):  # A11
    d = choose_handler(alliance(aid), EXECS, {})
    assert (d.queue, d.handler_exec_id, d.reason) == ("supervisor", None, reason)


def test_unmatched_and_unknown_code_go_to_supervisor():  # A9
    assert choose_handler(None, EXECS, {}).reason == "unmatched"
    assert choose_handler(None, EXECS, {}, unknown_code=True).reason == "unknown_code"


def test_inactive_owner_falls_back_to_an_active_colleague():
    execs = {**EXECS, "E01": Executive("E01", "Mariana", "MX", False, 0)}
    d = choose_handler(alliance("A001"), execs, {})
    assert (d.queue, d.handler_exec_id, d.reason) == ("exec", "E02", "owner_inactive")


def test_inactive_owner_and_nobody_else_goes_to_supervisor():
    execs = {k: Executive(k, v.name, v.market, False, 0) for k, v in EXECS.items()}
    assert choose_handler(alliance("A001"), execs, {}).queue == "supervisor"


def test_every_decision_has_a_human_or_the_supervisor():  # D6 invariant, exhaustive over the dataset
    for a in ALLIANCES:
        for loads in ({}, {e: 99 for e in EXECS}):
            d = choose_handler(a, EXECS, loads)
            assert d.queue in {"exec", "exec_waiting", "supervisor", "support"}
            if d.queue in {"exec", "exec_waiting"}:
                assert d.handler_exec_id is not None and EXECS[d.handler_exec_id].active
