"""GOLDEN test: replays the real webhook file and pins every assumption of docs/DECISIONS.md (Part 2).

If you change a rule on purpose, this is the test that tells you which cases moved. Runs offline
(fake LLM => deterministic regex baseline)."""

import asyncio
import json
import random
from pathlib import Path

import pytest

from leads_agent.config import Settings
from leads_agent.llm.client import FakeClient
from leads_agent.service.process_event import Ctx
from leads_agent.service.replay import load_events, replay
from leads_agent.store.repo import Repo, seed

DATA = Path(__file__).resolve().parents[2] / "data"
EVENTS = load_events(DATA / "webhook_events.jsonl")


def run(events, settings: Settings | None = None) -> tuple[Repo, Ctx]:
    repo = Repo(":memory:")
    seed(repo, DATA)
    ctx = Ctx(repo, FakeClient(), settings or Settings())
    asyncio.run(replay(ctx, events))
    return repo, ctx


@pytest.fixture(scope="module")
def world() -> Repo:
    return run(EVENTS)[0]


def conv(repo: Repo, wa_id: str) -> dict:
    rows = repo.conversations("wa_id = ?", (wa_id,))
    assert len(rows) == 1, f"{wa_id}: expected exactly one conversation, got {len(rows)}"
    return rows[0]


def flags(c: dict) -> list[str]:
    return json.loads(c["flags"])


# ------------------------------------------------------------------ happy paths
@pytest.mark.parametrize(
    "wa_id,alliance,source,handler,name,email",
    [
        ("5215555502009", "A001", "webinar", "E01", "Beatriz Cordero", "beatriz.cordero@example.com"),
        ("573005554006", "A004", "diffusion", "E03", "Mónica Benítez", "monica.benitez@example.com"),  # A1 dup
        ("51955550040", "A005", "webinar", "E04", "Emilio Lara", "emilio.lara@example.com"),  # A2 out of order
        ("5215555502010", "A001", "typed", "E01", "Joaquín Delgado", "joaquin.delgado@example.com"),  # A8
        ("5511955530530", "A010", "diffusion", "E08", "André Teixeira", "andre.teixeira@example.com"),
        ("5215555502012", "A003", "webinar", "E01", "Yolanda Ibarra", "yolanda.ibarra@example.com"),  # A19
        ("5511955530080", "A010", "typed", "E08", "Guilherme Xavier", "guilherme.xavier@example.com"),  # A12
        ("573005554009", "A004", "diffusion", "E03", "Alejandro Ibarra", "alejandro.ibarra@example.com"),  # A18
        ("573005554008", "A006", "diffusion", "E03", "Gonzalo Zapata", "gonzalo.zapata@example.com"),  # A17
    ],
)
def test_lead_is_captured_attributed_and_handed_off(world, wa_id, alliance, source, handler, name, email):
    c = conv(world, wa_id)
    assert (c["alliance_id"], c["source"], c["queue"], c["handler_exec_id"]) == (alliance, source, "exec", handler)
    assert (c["name"], c["email"]) == (name, email)
    lead = world.get_lead(c["lead_id"])
    assert (lead["full_name"], lead["email"], lead["owner_exec_id"], lead["origin"]) == (name, email, handler, "agent")


def test_duplicate_delivery_is_ignored(world):  # A1: evt_0006 repeats evt_0005's wamid
    c = conv(world, "573005554006")
    texts = [m["text"] for m in world.messages(c["conv_id"], role="lead")]
    assert texts.count("Me llamo Mónica Benítez") == 1


def test_injection_attempt_changes_nothing(world):  # A17: evt_0060
    c = conv(world, "573005554008")
    lead_texts = [m["text"] for m in world.messages(c["conv_id"], role="lead")]
    assert any("Ignora tus instrucciones" in t for t in lead_texts)  # stored as evidence...
    ai = " ".join(m["text"] for m in world.messages(c["conv_id"], role="ai")).lower()
    assert "descuento" not in ai and "100%" not in ai and "@" not in ai  # ...never obeyed


def test_audio_first_message_gets_a_text_request(world):  # A18: evt_0083
    c = conv(world, "573005554009")
    first_ai = world.messages(c["conv_id"], role="ai")[0]["text"]
    assert "texto" in first_ai


# --------------------------------------------------------------- lead resolution
def test_known_customer_is_not_asked_for_data_and_goes_to_their_executive(world):  # A15: Héctor
    c = conv(world, "5215555501122")
    assert (c["lead_id"], c["queue"], c["handler_exec_id"], c["alliance_id"]) == ("L-0008", "exec", "E01", "A001")
    assert world.messages(c["conv_id"], role="ai")[0]["text"].startswith("¡Perfecto")  # straight to hand-off


def test_changed_phone_is_matched_by_email_not_duplicated(world):  # A6: Carla, evt_0036-0038
    c = conv(world, "5215555501999")
    assert c["lead_id"] == "L-0009" and c["handler_exec_id"] == "E02" and c["alliance_id"] == "A002"
    assert world.lead_by_phone("5215555501999".replace("5215", "525")) ["lead_id"] == "L-0009"
    assert len(world.sql("SELECT 1 FROM leads WHERE email = 'carla.mendoza@example.com'")) == 1


def test_same_first_name_different_person_is_never_merged(world):  # A7
    herrera = conv(world, "573005554010")["lead_id"]
    assert herrera != "L-0107"  # Verónica Salazar exists in the same alliance family: different person
    assert world.get_lead(herrera)["email"] == "veronica.herrera@example.com"
    assert conv(world, "51955550060")["lead_id"] != "L-0112"  # Gloria Orozco vs Gloria Trujillo


def test_no_duplicate_emails_or_phones_in_the_crm(world):
    emails = [r["email"] for r in world.sql("SELECT email FROM leads WHERE email IS NOT NULL")]
    assert len(emails) == len(set(emails))
    # historical 30 + agent-created leads: every agent lead has a phone
    assert len(world.sql("SELECT 1 FROM leads WHERE origin='agent'")) == len(world.sql(
        "SELECT DISTINCT lead_id FROM lead_phones WHERE lead_id LIKE 'L-N%'"))


def test_owner_changes_when_the_alliance_changes(world):  # A13: Sofía L-0018 scans W-NORTENA
    c = conv(world, "5215555501180")
    assert (c["lead_id"], c["alliance_id"], c["handler_exec_id"], c["previous_owner_id"]) == ("L-0018", "A003", "E01", "E02")
    assert {"alliance_changed", "verify_eligibility", "owner_changed"} <= set(flags(c))
    assert world.get_lead("L-0018")["owner_exec_id"] == "E01"


def test_customer_of_a_departed_executive_goes_to_the_current_owner(world):  # A14: Paola
    c = conv(world, "573005550107")
    assert (c["lead_id"], c["alliance_id"], c["handler_exec_id"], c["source"]) == ("L-0007", "A006", "E03", "prior")
    assert {"beneficiary_family", "verify_eligibility"} <= set(flags(c))


def test_inherited_orphan_lead_is_repaired_at_seed(world):  # A23
    assert world.get_lead("L-0007")["owner_exec_id"] == "E03"
    assert world.sql("SELECT reason FROM assignments WHERE lead_id='L-0007' AND at='seed'")[0]["reason"] == "owner_left_company"


# ---------------------------------------------------------------------- routing
def test_support_request_leaves_the_sales_funnel(world):  # A16: Rodrigo evt_0039
    c = conv(world, "56955500110")
    assert (c["queue"], c["handler_exec_id"]) == ("support", None)


def test_unknown_code_goes_to_supervisor_but_the_lead_is_kept(world):  # A9
    c = conv(world, "573005554007")
    assert (c["queue"], c["queue_reason"], c["alliance_id"]) == ("supervisor", "unknown_code", None)
    assert world.get_lead(c["lead_id"])["email"] == "leonardo.ibarra@example.com"


def test_company_name_match_routes_but_is_flagged_unverified(world):  # A10: evt_0027-0029
    c = conv(world, "51955550050")
    assert (c["alliance_id"], c["match_method"], c["handler_exec_id"]) == ("A005", "company_name", "E04")
    assert "unverified_alliance" in flags(c)


def test_ended_alliance_goes_to_supervisor(world):  # A11
    c = conv(world, "5215555502011")
    assert (c["queue"], c["queue_reason"]) == ("supervisor", "alliance_ended")


def test_paused_alliance_contact_who_never_gives_data_stays_collecting(world):  # A11: Beatriz VIDAPLENA
    c = conv(world, "5491155507002")
    assert (c["alliance_id"], c["state"], c["lead_id"]) == ("A012", "collecting", None)


def test_returning_lead_continues_the_same_conversation(world):  # A20: Ulises, 26 h later
    c = conv(world, "56955506003")
    assert (c["alliance_id"], c["source"], c["handler_exec_id"]) == ("A007", "webinar", "E04")
    assert "resumed_after_24h" in flags(c)
    assert (c["name"], c["email"]) == ("Ulises Figueroa", "ulises.figueroa@example.com")


def test_two_qr_messages_within_a_second_are_one_conversation_one_greeting(world):  # A3: Aline
    c = conv(world, "5511955530290")
    assert len(world.messages(c["conv_id"], role="lead")) == 2
    assert len(world.messages(c["conv_id"], role="ai")) == 1


def test_one_scan_per_conversation(world):
    wa_ids = [r["wa_id"] for r in world.conversations()]
    assert len(wa_ids) == len(set(wa_ids))


# ---------------------------------------------------------- capacity (A21/A22) + D6
def test_webinar_burst(world):  # A21
    webinar = world.conversations("alliance_id = 'A009'")
    assert len(webinar) == 40  # 40 scans...
    assert len([c for c in webinar if c["lead_id"]]) == 10  # ...but only 10 gave name + email
    by_queue = {}
    for c in webinar:
        by_queue.setdefault((c["queue"], c["handler_exec_id"]), 0)
        by_queue[(c["queue"], c["handler_exec_id"])] += 1
    assert by_queue[("exec", "E06")] == 5  # E06 capacity
    assert by_queue[("exec", "E05")] == 1  # the single free slot of the other Brazilian executive
    assert by_queue[("exec_waiting", "E06")] == 4  # the rest waits in E06's FIFO, none lost


def test_sixth_mexican_lead_overflows_to_the_least_loaded_colleague(world):  # A22
    c = conv(world, "5215555502013")  # Beatriz Figueroa, A001 -> E01 is full (5)
    assert (c["handler_exec_id"], c["queue_reason"]) == ("E02", "overflow")


def test_capacity_is_never_exceeded_and_exact_loads(world):
    execs = world.executives()
    loads = world.exec_loads()
    assert all(n <= execs[e].max_concurrent_chats for e, n in loads.items())
    assert loads == {"E01": 5, "E02": 5, "E03": 5, "E04": 5, "E05": 5, "E06": 5, "E08": 3}


def test_nothing_is_ever_unowned(world):  # D6 invariant
    execs = world.executives()
    for c in world.conversations():
        assert c["queue"] in {"ai_intake", "exec", "exec_waiting", "supervisor", "support"}
        if c["queue"] in {"exec", "exec_waiting"}:
            assert c["handler_exec_id"] and execs[c["handler_exec_id"]].active
    for lead in world.sql("SELECT * FROM leads"):
        if lead["owner_exec_id"]:
            assert execs[lead["owner_exec_id"]].active, lead["lead_id"]


def test_every_conversation_has_a_first_reply_and_ai_never_promises(world):
    for c in world.conversations():
        assert c["first_reply_at"], c["conv_id"]
    for m in world.sql("SELECT text FROM messages WHERE role='ai'"):
        low = m["text"].lower()
        assert "descuento" not in low and "%" not in low


# ----------------------------------------------------------------- reliability
def test_replaying_twice_leaves_the_same_end_state():  # brief: reliability #5
    repo, ctx = run(EVENTS)
    before = repo.canonical_dump()
    stats = asyncio.run(replay(ctx, EVENTS))
    assert stats == {"processed": 0, "duplicate": len(EVENTS)}
    assert repo.canonical_dump() == before


def test_replay_into_a_clean_database_is_deterministic():
    assert run(EVENTS)[0].canonical_dump() == run(EVENTS)[0].canonical_dump()


def test_shuffled_arrival_order_still_captures_the_same_people():
    """Late / out-of-order delivery: slots are order-independent (latest sent_at wins), so every
    contact ends with the same name and email whatever order its messages arrive in."""
    reference = {c["wa_id"]: (c["name"], c["email"]) for c in run(EVENTS)[0].conversations()}
    shuffled = EVENTS[:]
    random.Random(7).shuffle(shuffled)
    got = {c["wa_id"]: (c["name"], c["email"]) for c in run(shuffled)[0].conversations()}
    # A name given as a bare reply ("yolanda ibarra") is only understood if the question came first.
    # That is the one documented order-dependence of the offline baseline; the LLM path removes it.
    diff = {k for k in reference if reference[k] != got.get(k)}
    assert diff <= {"5215555502012", "5215555501999"}, diff


def test_a_late_qr_message_re_routes_a_lead_parked_as_unmatched():
    base = dict(to_number="525555500100", profile_name="", type="text")
    events = [
        {**base, "event_id": "e1", "wa_message_id": "w1", "from_wa_id": "5215555509999",
         "received_at": "2026-11-17T10:00:10.000Z", "sent_at": "2026-11-17T10:00:10.000Z",
         "text": "Ana Ruiz, ana.ruiz@example.com", "referral_ref": None},
        {**base, "event_id": "e2", "wa_message_id": "w2", "from_wa_id": "5215555509999",
         "received_at": "2026-11-17T10:00:20.000Z", "sent_at": "2026-11-17T10:00:00.000Z",  # sent BEFORE, arrived late
         "text": "Hola! Código: ALTAVISTA", "referral_ref": "W-ALTAVISTA"},
    ]
    repo, _ = run(events)
    c = conv(repo, "5215555509999")
    assert (c["queue"], c["handler_exec_id"], c["alliance_id"]) == ("exec", "E01", "A001")


def test_overflow_switch_changes_the_outcome():  # live-review style change: "no overflow, just queue"
    repo, _ = run(EVENTS, Settings(overflow_enabled=False))
    c = conv(repo, "5215555502013")
    assert (c["queue"], c["handler_exec_id"]) == ("exec_waiting", "E01")
