"""Extractor post-processing and the eval runner, using a scripted LLM (no network)."""

import json
from pathlib import Path

import pytest

from leads_agent.config import Settings
from leads_agent.evaluation import evaluate
from leads_agent.llm.client import LLMError, LLMResponse
from leads_agent.llm.extractor import extract

TURNS = [
    {"role": "lead", "text": "Hola código ALTAVISTA"},
    {"role": "executive", "text": "Plan Grupal 12 meses, 12 pagos de 499 pesos."},
    {"role": "lead", "text": "Listo, ya pagué."},
]


class Scripted:
    """Returns queued responses; an Exception in the queue is raised instead."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls = 0

    async def complete_json(self, *, task, system, user, key):
        self.calls += 1
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMResponse(data=item, tokens_in=100, tokens_out=20)


GOOD = {
    "customer_profile": "working_professional",
    "motivation": "career_growth",
    "product_offered": "group_12m",
    "final_offer_quote": "12 pagos de 499 pesos",
    "purchased": True,
    "reason_not_purchased": None,
}


async def test_price_is_computed_by_code_from_the_quote():
    ex = await extract(Scripted(GOOD), TURNS, alliance_country="MX")
    assert ex.as_dict()["price_offered"] == {"amount": 499, "currency": "MXN", "period": "monthly"}
    assert ex.tokens_in == 100


async def test_hallucinated_quote_is_dropped():
    bad = {**GOOD, "final_offer_quote": "12 pagos de 100 pesos"}
    ex = await extract(Scripted(bad), TURNS, alliance_country="MX")
    assert ex.price_offered is None
    assert any("not found in transcript" in w for w in ex.warnings)


async def test_purchased_clears_reason():
    contradictory = {**GOOD, "reason_not_purchased": "price"}
    ex = await extract(Scripted(contradictory), TURNS, alliance_country="MX")
    assert ex.purchased is True and ex.reason_not_purchased is None


async def test_product_none_forces_no_price():
    none_offer = {**GOOD, "product_offered": "none", "purchased": False, "reason_not_purchased": "not_interested"}
    ex = await extract(Scripted(none_offer), TURNS, alliance_country="MX")
    assert ex.price_offered is None


async def test_invalid_enum_retries_once_then_succeeds():
    client = Scripted({**GOOD, "motivation": "fun"}, GOOD)
    ex = await extract(client, TURNS, alliance_country="MX")
    assert client.calls == 2 and ex.motivation == "career_growth"


async def test_two_failures_raise():
    with pytest.raises(LLMError):
        await extract(Scripted(LLMError("boom"), LLMError("boom")), TURNS)


async def test_eval_survives_a_bad_row_and_works_without_labels(tmp_path: Path):
    f = tmp_path / "set.jsonl"
    f.write_text(
        json.dumps({"conversation_id": "ok", "alliance_id": "A001", "turns": TURNS}) + "\n"
        + "{not json\n"
        + json.dumps({"conversation_id": "empty", "turns": []}) + "\n",
        "utf-8",
    )
    settings = Settings(data_dir=Path(__file__).resolve().parents[2] / "data")
    report = await evaluate(Scripted(GOOD), f, settings)
    assert report["rows"] == 3
    assert len(report["row_errors"]) == 2  # the bad row and the empty row failed alone
    assert report["scores_per_run"][0]["labelled_rows"] == 0  # no expected labels -> nothing scored


async def test_eval_scores_against_labels(tmp_path: Path):
    f = tmp_path / "set.jsonl"
    expected = {**GOOD, "price_offered": {"amount": 499, "currency": "MXN", "period": "monthly"}}
    expected.pop("final_offer_quote")
    f.write_text(
        json.dumps({"conversation_id": "c1", "alliance_id": "A001", "turns": TURNS, "expected": expected}),
        "utf-8",
    )
    settings = Settings(data_dir=Path(__file__).resolve().parents[2] / "data")
    report = await evaluate(Scripted(GOOD), f, settings)
    assert report["mean_accuracy"]["price_amount"] == 1.0
    assert report["scores_per_run"][0]["exact_match_rows"] == 1
