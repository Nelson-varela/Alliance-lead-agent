"""Fixed replies used when the LLM is slow, down, or breaks a guardrail. They guarantee the sub-minute
first reply (brief: 'first reply in under a minute'). Keys are the actions of intake_fsm."""

from __future__ import annotations

from leads_agent.core import intake_fsm as fsm

TEMPLATES: dict[str, dict[str, str]] = {
    "es": {
        fsm.ASK_BOTH: "¡Hola! Con gusto te ayudo. ¿Me compartes tu nombre completo y tu correo electrónico?",
        fsm.ASK_NAME: "¡Gracias! ¿Me compartes tu nombre completo?",
        fsm.ASK_EMAIL: "¡Gracias! ¿Me compartes tu correo electrónico?",
        fsm.ASK_VALID_EMAIL: "Ese correo parece incompleto. ¿Me lo escribes de nuevo, por favor?",
        fsm.ASK_TEXT: "¡Hola! Por ahora solo puedo leer mensajes de texto. ¿Me escribes tu nombre y correo?",
        fsm.HANDOFF: "¡Perfecto, gracias! Un asesor te escribirá por este mismo chat muy pronto.",
        fsm.SUPPORT: "Gracias por avisarnos. Pasamos tu caso al equipo de soporte para ayudarte.",
        fsm.NO_REPLY: "",
    },
    "pt": {
        fsm.ASK_BOTH: "Olá! Será um prazer ajudar. Pode me informar seu nome completo e seu e-mail?",
        fsm.ASK_NAME: "Obrigado! Pode me informar seu nome completo?",
        fsm.ASK_EMAIL: "Obrigado! Pode me informar seu e-mail?",
        fsm.ASK_VALID_EMAIL: "Esse e-mail parece incompleto. Pode escrever de novo, por favor?",
        fsm.ASK_TEXT: "Olá! Por enquanto só consigo ler mensagens de texto. Pode escrever seu nome e e-mail?",
        fsm.HANDOFF: "Perfeito, obrigado! Um consultor vai falar com você neste mesmo chat em breve.",
        fsm.SUPPORT: "Obrigado por avisar. Vamos encaminhar seu caso ao suporte para ajudar você.",
        fsm.NO_REPLY: "",
    },
}


def template_reply(action: str, language: str) -> str:
    return TEMPLATES.get(language, TEMPLATES["es"])[action]
