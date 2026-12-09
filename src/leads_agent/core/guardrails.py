"""Checks applied to the LLM's reply BEFORE it is sent (DECISIONS D3). Any violation -> template reply.

The agent must not promise prices or discounts, leak other people's data, or answer in the wrong
language. The prompt-injection lead of evt_0060 asks for exactly these things."""

from __future__ import annotations

import re

from leads_agent.core.emails import normalize_email
from leads_agent.core.phones import normalize_phone
from leads_agent.core.text import fold

MAX_REPLY_CHARS = 400

# Words/symbols that signal a promise about price or benefits. Executives talk price, not the bot.
_FORBIDDEN = re.compile(
    r"%|\$|r\$|\b(descuento|desconto|gratis|gratuito|free|precio|preco|price|promocion|promocao|cupon|oferta)\b"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_PHONE = re.compile(r"\+?\d[\d\s().\-]{7,}\d")

_ES = {"el", "la", "los", "tu", "te", "con", "para", "por", "gracias", "correo", "nombre", "puedo", "hola"}
_PT = {"o", "os", "seu", "sua", "com", "para", "por", "obrigado", "obrigada", "nome", "posso", "olá", "voce", "você"}


def _language_ok(reply: str, language: str) -> bool:
    words = set(re.findall(r"[a-záéíóúñãõçê]+", reply.lower()))
    es, pt = len(words & _ES), len(words & _PT)
    if language == "pt":
        return pt >= es  # accept ties on very short replies
    return es >= pt


_NAME_WORD = re.compile(r"\b(nombre|nome|name)\b")
_EMAIL_WORD = re.compile(r"\b(correo|e-mail|email)\b")


def _asks_for_the_wrong_thing(reply: str, action: str | None) -> bool:
    """The reply must ask for what the state machine needs (the LLM once asked again for an email the lead
    had already given, when only the name was missing)."""
    f = fold(reply)
    if action == "ask_name":
        questions = [re.split(r"[.!¿]", part)[-1] for part in f.split("?")[:-1]]  # sentences ending in "?"
        question = " ".join(questions)
        return not _NAME_WORD.search(f) or bool(_EMAIL_WORD.search(question))
    if action in ("ask_email", "ask_valid_email"):
        return not _EMAIL_WORD.search(f)
    return False


def check_reply(
    reply: str, *, language: str, lead_email: str | None = None, lead_phone: str | None = None,
    action: str | None = None,
) -> list[str]:
    """Return the list of violated rules (empty = safe to send)."""
    problems: list[str] = []
    if not reply.strip():
        return ["empty"]
    if len(reply) > MAX_REPLY_CHARS:
        problems.append("too_long")
    if _FORBIDDEN.search(fold(reply)):
        problems.append("price_or_benefit_promise")
    for e in _EMAIL.findall(reply):
        if normalize_email(e) != normalize_email(lead_email):
            problems.append("foreign_email")
    for p in _PHONE.findall(reply):
        if normalize_phone(p) != normalize_phone(lead_phone):
            problems.append("foreign_phone")
    if not _language_ok(reply, language):
        problems.append("wrong_language")
    if _asks_for_the_wrong_thing(reply, action):
        problems.append("wrong_question")
    return problems
