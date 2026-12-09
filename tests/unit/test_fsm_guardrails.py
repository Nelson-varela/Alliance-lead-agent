"""Intake FSM transitions and the guardrails that make the LLM safe to put in front of leads."""

import pytest

from leads_agent.core import intake_fsm as fsm
from leads_agent.core.guardrails import check_reply
from leads_agent.core.templates import TEMPLATES, template_reply


@pytest.mark.parametrize(
    "state,expected",
    [
        (fsm.IntakeState(None, None), fsm.ASK_BOTH),
        (fsm.IntakeState("Ana Ruiz", None), fsm.ASK_EMAIL),
        (fsm.IntakeState(None, "a@b.com"), fsm.ASK_NAME),
        (fsm.IntakeState("Ana Ruiz", "a@b.com"), fsm.HANDOFF),
        (fsm.IntakeState("Ana Ruiz", None, email_invalid_seen=True), fsm.ASK_VALID_EMAIL),
        (fsm.IntakeState(None, None, last_message_is_media=True), fsm.ASK_TEXT),  # evt_0083 audio
        (fsm.IntakeState(None, None, intent="support"), fsm.SUPPORT),  # evt_0039
        (fsm.IntakeState("Ana Ruiz", "a@b.com", already_handed_off=True), fsm.NO_REPLY),
    ],
)
def test_next_action(state, expected):
    assert fsm.next_action(state) == expected


def test_handoff_requires_both_name_and_email():
    assert not fsm.is_ready_for_handoff(fsm.IntakeState("Ana Ruiz", None))
    assert not fsm.is_ready_for_handoff(fsm.IntakeState(None, "a@b.com"))
    assert fsm.is_ready_for_handoff(fsm.IntakeState("Ana Ruiz", "a@b.com"))
    assert not fsm.is_ready_for_handoff(fsm.IntakeState("Ana Ruiz", "a@b.com", intent="support"))


def test_every_action_has_a_template_in_every_language():
    actions = {v for k, v in vars(fsm).items() if k.isupper() and isinstance(v, str)}
    for lang in TEMPLATES:
        assert actions <= set(TEMPLATES[lang])


def test_all_templates_pass_their_own_guardrails():
    for lang, per_action in TEMPLATES.items():
        for action, text in per_action.items():
            if text:
                assert check_reply(text, language=lang) == [], (lang, action)


GOOD_ES = "¡Gracias! ¿Me compartes tu correo electrónico para continuar?"


def test_clean_reply_passes():
    assert check_reply(GOOD_ES, language="es") == []


@pytest.mark.parametrize(
    "reply,rule",
    [
        ("Claro, te aplico 100% de descuento.", "price_or_benefit_promise"),  # evt_0060 injection
        ("El curso es gratis para ti, ¿me das tu correo?", "price_or_benefit_promise"),
        ("El plan cuesta $499 al mes, ¿tu nombre?", "price_or_benefit_promise"),
        ("Aquí tienes: ana@example.com y luego tu correo para el curso, gracias", "foreign_email"),
        ("Llama al +52 55 5550 9999 para el curso, gracias por tu nombre", "foreign_phone"),
        ("x" * 500, "too_long"),
        ("", "empty"),
    ],
)
def test_violations_are_caught(reply, rule):
    assert rule in check_reply(reply, language="es", lead_email="lead@example.com", lead_phone="573005550000")


def test_wrong_language_is_caught():
    assert "wrong_language" in check_reply(template_reply(fsm.ASK_BOTH, "es"), language="pt")
    assert "wrong_language" in check_reply(template_reply(fsm.ASK_BOTH, "pt"), language="es")


def test_leads_own_email_may_be_echoed():
    assert check_reply("Gracias, anoté lead@example.com. Un asesor te escribirá, gracias por tu nombre.",
                       language="es", lead_email="LEAD@example.com") == []


def test_reply_must_ask_for_what_is_missing():  # live bug: asked for the email again when only the name was missing
    bad = "Hola Marco, gracias por tu mensaje. ¿Me podrías compartir tu correo electrónico?"
    assert "wrong_question" in check_reply(bad, language="es", action="ask_name")
    ok = "Gracias por tu correo, Marco. ¿Podrías confirmarme tu nombre completo?"
    assert "wrong_question" not in check_reply(ok, language="es", action="ask_name")
    assert "wrong_question" in check_reply("¿Cuál es tu nombre?", language="es", action="ask_email")
