"""Post-conversation extraction of the 5 fields (+ purchased).

Split of work (see DECISIONS D3/D10): the LLM picks the categorical labels and QUOTES the final offer;
code turns the quote into amount/currency/period and rejects quotes that are not in the transcript.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from leads_agent.core.price_parser import COUNTRY_CURRENCY, Price, parse_price
from leads_agent.core.text import fold
from leads_agent.llm.client import LLMClient, LLMError, LLMResponse

PROMPT_VERSION = "extraction-v2"
_SYSTEM = (Path(__file__).parent / "prompts" / "extraction.md").read_text("utf-8")

Profile = Literal["working_professional", "manager", "student", "parent_buying_for_family", "job_seeker"]
Motivation = Literal[
    "career_growth", "travel", "relocation", "studies", "personal_development", "required_by_employer"
]
Product = Literal["group_6m", "group_12m", "private_12m", "junior_12m", "none"]
Reason = Literal["price", "timing", "needs_to_consult", "not_interested", "no_response", "payment_issue"]

LANGUAGE_CURRENCY = {"pt": "BRL"}  # last-resort default when the alliance country is unknown


class RawExtraction(BaseModel):
    """Exactly what the LLM must return. Enums are enforced by pydantic."""

    customer_profile: Profile
    motivation: Motivation
    product_offered: Product
    final_offer_quote: str | None = None
    purchased: bool
    reason_not_purchased: Reason | None = None


@dataclass
class Extraction:
    customer_profile: str
    motivation: str
    product_offered: str
    price_offered: Price | None
    purchased: bool
    reason_not_purchased: str | None
    warnings: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0

    def as_dict(self) -> dict[str, Any]:
        price = None
        if self.price_offered:
            p = self.price_offered
            amount = int(p.amount) if float(p.amount).is_integer() else p.amount
            price = {"amount": amount, "currency": p.currency, "period": p.period}
        return {
            "customer_profile": self.customer_profile,
            "motivation": self.motivation,
            "product_offered": self.product_offered,
            "price_offered": price,
            "purchased": self.purchased,
            "reason_not_purchased": self.reason_not_purchased,
        }


def format_transcript(turns: list[dict[str, str]]) -> str:
    return "\n".join(f"[{t['role']}] {t['text']}" for t in turns)


def default_currency(alliance_country: str | None, language: str | None) -> str | None:
    if alliance_country and alliance_country in COUNTRY_CURRENCY:
        return COUNTRY_CURRENCY[alliance_country]
    return LANGUAGE_CURRENCY.get(language or "")


def _quote_in_transcript(quote: str, transcript: str) -> bool:
    return fold(quote) in fold(transcript)


def reconcile(
    raw: RawExtraction, transcript: str, currency: str | None
) -> tuple[Extraction, list[str]]:
    """Deterministic post-processing: parse the price, verify the quote, enforce consistency."""
    warnings: list[str] = []
    price: Price | None = None
    quote = raw.final_offer_quote

    if raw.product_offered == "none":
        if quote:
            warnings.append("product none but a price quote was returned; price dropped")
    elif quote:
        if not _quote_in_transcript(quote, transcript):
            warnings.append("final_offer_quote not found in transcript; price dropped")
        else:
            price = parse_price(quote, currency)
            if price is None:
                warnings.append("no amount found in final_offer_quote")
    else:
        warnings.append("product offered but no price quote")

    purchased, reason = raw.purchased, raw.reason_not_purchased
    if purchased and reason is not None:
        warnings.append("purchased=true so reason_not_purchased was cleared")
        reason = None
    if not purchased and reason is None:
        warnings.append("purchased=false but no reason given")

    return (
        Extraction(
            customer_profile=raw.customer_profile,
            motivation=raw.motivation,
            product_offered=raw.product_offered,
            price_offered=price,
            purchased=purchased,
            reason_not_purchased=reason,
            warnings=warnings,
        ),
        warnings,
    )


async def extract(
    client: LLMClient,
    turns: list[dict[str, str]],
    *,
    alliance_country: str | None = None,
    language: str | None = None,
    conversation_key: str = "conv",
) -> Extraction:
    """Run one extraction. Retries once on invalid output. Raises LLMError if both attempts fail."""
    transcript = format_transcript(turns)
    user = f"<conversation>\n{transcript}\n</conversation>\nReturn the JSON object."
    key = f"extract:{conversation_key}:{PROMPT_VERSION}:{hashlib.sha1(transcript.encode()).hexdigest()[:10]}"
    tokens_in = tokens_out = 0
    last_err: Exception | None = None
    for _attempt in range(2):
        try:
            resp: LLMResponse = await client.complete_json(
                task="extraction", system=_SYSTEM, user=user, key=key
            )
            tokens_in += resp.tokens_in
            tokens_out += resp.tokens_out
            raw = RawExtraction.model_validate(resp.data)
        except (LLMError, ValidationError) as exc:
            last_err = exc
            continue
        result, _ = reconcile(raw, transcript, default_currency(alliance_country, language))
        result.tokens_in, result.tokens_out = tokens_in, tokens_out
        return result
    raise LLMError(f"extraction failed after retry: {last_err}")
