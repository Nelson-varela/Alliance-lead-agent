"""Deterministic reading of one lead message: name, email, language, support / family signals.

This is the BASELINE of the intake agent. The LLM can add to it (e.g. understand 'Soy Ana, mucho gusto'),
but if the LLM is slow, down, or absent (fake mode, tests) the intake still works from these rules.
That is why replay is deterministic without an API key (DECISIONS D3/D4)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from leads_agent.core.emails import find_valid_email, looks_like_invalid_email
from leads_agent.core.text import fold

_CAP = r"[A-ZÁÉÍÓÚÑÃÕÇ][\wáéíóúñãõçêâîôû'’\-]*"
# Trigger is case-insensitive, the NAME must be capitalised ("Soy analista" is not a name).
_NAME_TRIGGER = re.compile(
    rf"\b(?i:me llamo|mi nombre es|soy|meu nome é|meu nome e|sou|my name is)\s+({_CAP}(?:\s+{_CAP}){{0,3}})"
)
_PREFIX = re.compile(r"^(?i:me llamo|mi nombre es|soy|meu nome é|meu nome e|sou|my name is)\s+")
# "luis soto email: x@y.com" / "ana ruiz, mi correo es x@y.com": drop the label that precedes the address
_LABEL_TAIL = re.compile(r"[\s,;:\-–]*(?i:(?:(?:con|y|e|mi|su|tu|com|meu|minha|my|and)\s+)*(?:correo(?:\s+electr[oó]nico)?|e-?mail|mail|c[oó]digo|contacto)(?:\s+es)?)?[\s,;:\-–]*$")
_EMAIL_ANY = re.compile(r"[A-Za-z0-9._%+\-]+@\S+")
_NAME_WORD = re.compile(r"[A-Za-zÁÉÍÓÚÑÃÕÇáéíóúñãõçêâîôû'’\-]{2,}")
# Words that are never part of a person's name in these messages.
_NOT_NAME = {
    "hola", "buenas", "buenos", "tardes", "dias", "noches", "gracias", "ok", "listo", "si", "no",
    "oi", "ola", "obrigado", "obrigada", "bom", "boa", "dia", "tarde", "noite", "claro", "bueno", "ya",
    "mi", "meu", "minha", "correo", "email", "e-mail", "es", "é", "mail", "codigo", "perdon", "perdão",
    "quiero", "quero", "informacion", "informacao", "curso", "cursos", "ingles", "inglês",
    # filler / function words: "solo pablo", "es obligatorio", "pues carlos" are not full names
    "solo", "solamente", "nomas", "apenas", "somente", "nada", "pues", "pero", "mas", "mais", "porque",
    "para", "que", "con", "sin", "el", "la", "los", "las", "un", "una", "de", "del", "yo", "eu", "me", "se",
    "lo", "nao", "nem", "ja", "esto", "eso", "isso", "entonces", "entao", "tambien", "tambem", "obligatorio",
    "obrigatorio", "por", "favor", "porfa", "jaja", "jeje", "ah", "ahh", "eh", "uh",
}
_SUPPORT = (
    "plataforma", "no puedo entrar", "no puedo acceder", "nao consigo entrar", "nao consigo acessar",
    "mi clase", "minha aula", "contrasena", "senha",
)
_FAMILY = re.compile(
    r"\bpara (?:mi|meu|minha) (?:esposo|esposa|marido|mujer|hij[oa]|filh[oa]|pareja|madre|padre|mama|papa|"
    r"hermano|hermana|novi[oa]|namorad[oa])\b"
)
_ES_WORDS = {"hola", "quiero", "informacion", "correo", "llamo", "soy", "buenas", "buenos", "gracias", "mucho"}
_PT_WORDS = {"oi", "ola", "quero", "informacoes", "voce", "obrigado", "obrigada", "meu", "nome", "sou", "saber"}


@dataclass(frozen=True)
class Signals:
    name: str | None
    email: str | None
    email_invalid: bool  # the message tried to give an email but it is malformed
    support: bool
    family_beneficiary: bool
    language: str | None  # es | pt | None when unclear


def valid_name(candidate: str | None) -> str | None:
    """A usable full name: 2-5 alphabetic words, none of them filler. Returns it Title-cased or None."""
    if not candidate:
        return None
    words = candidate.strip(" ,.-–:;!").split()
    if not 2 <= len(words) <= 5 or len(" ".join(words)) > 60:
        return None
    if not all(_NAME_WORD.fullmatch(w) for w in words):
        return None
    if any(fold(w) in _NOT_NAME for w in words):
        return None
    return " ".join(w[:1].upper() + w[1:] if w.islower() and len(w) > 2 else w for w in words)


def detect_language(text: str) -> str | None:
    words = set(re.findall(r"[a-z]+", fold(text)))
    es, pt = len(words & _ES_WORDS), len(words & _PT_WORDS)
    if es == pt:
        return None
    return "es" if es > pt else "pt"


def read_message(text: str, *, expecting_name: bool = False) -> Signals:
    """`expecting_name`: the agent just asked for the name, so a bare 'yolanda ibarra' counts as one."""
    email = find_valid_email(text)
    name: str | None = None

    m = _NAME_TRIGGER.search(text)
    if m:
        name = valid_name(m.group(1))
    if not name:
        em = _EMAIL_ANY.search(text)
        if em:  # "Leonardo Ibarra, leonardo.ibarra@example.com" / "Gonzalo Figueroa - x@y.com"
            name = valid_name(_LABEL_TAIL.sub("", text[: em.start()]))
    if not name and expecting_name and not re.search(r"[\d@,.:;!?¿¡]", text):
        name = valid_name(_PREFIX.sub("", text.strip()))

    folded = fold(text)
    return Signals(
        name=name,
        email=email,
        email_invalid=looks_like_invalid_email(text) and email is None,
        support=any(s in folded for s in _SUPPORT),
        family_beneficiary=bool(_FAMILY.search(folded)),
        language=detect_language(text),
    )
