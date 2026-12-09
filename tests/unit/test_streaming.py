"""Streaming of the intake reply and latency bookkeeping."""

import json
from pathlib import Path

import httpx
import openai
from fastapi.testclient import TestClient

from leads_agent.api.app import create_app
from leads_agent.config import Settings
from leads_agent.llm import streaming
from leads_agent.llm.client import FakeClient, LiveClient
from leads_agent.llm.streaming import ReplyExtractor
from leads_agent.service.costing import llm_latency
from leads_agent.store.repo import Repo, seed

DATA = Path(__file__).resolve().parents[2] / "data"


def feed_in_pieces(raw: str, size: int) -> str:
    ex = ReplyExtractor()
    return "".join(ex.feed(raw[i : i + size]) for i in range(0, len(raw), size))


def test_extractor_returns_only_the_reply_text_whatever_the_chunking():
    payload = {"reply": 'Hola "Ana"\nTe escribimos pronto ñ é é \\ fin', "name": "Ana Ruiz", "intent": "sales"}
    raw = json.dumps(payload)  # ensure_ascii escapes: \n, \", é ...
    for size in (1, 2, 3, 5, 7, 50):
        assert feed_in_pieces(raw, size) == payload["reply"], size


def test_extractor_ignores_a_reply_that_is_not_a_string_and_keys_before_it():
    assert feed_in_pieces('{"reply": null, "name": "x"}', 3) == ""
    assert feed_in_pieces('{"name": "Zoe Lin", "reply": "Hola", "intent": "sales"}', 4) == "Hola"


class Delta:
    def __init__(self, content):
        self.delta = type("D", (), {"content": content})()


class Chunk:
    def __init__(self, content=None, usage=None):
        self.choices = [Delta(content)] if content is not None else []
        self.usage = usage


async def stream_of(pieces, fail_after=None):
    for i, p in enumerate(pieces):
        if fail_after is not None and i == fail_after:
            raise openai.APIStatusError("boom", response=httpx.Response(429, request=httpx.Request("POST", "http://x")), body=None)
        yield Chunk(p)
    yield Chunk(None, usage=type("U", (), {"prompt_tokens": 12, "completion_tokens": 7})())


class StreamStub:
    def __init__(self, plans):
        self.plans, self.calls, self.chat = plans, [], type("C", (), {})()
        self.chat.completions = self

    async def create(self, *, model, stream=False, **kw):
        assert stream is True
        self.calls.append(model)
        return stream_of(*self.plans[model])


def live(plans):
    stub = StreamStub(plans)
    c = LiveClient(Settings(llm_model="a", llm_fallback_models=("b",), llm_api_key="x"), client=stub)
    return c, stub


def drain(sink):
    out = []
    while not sink.queue.empty():
        out.append(sink.queue.get_nowait())
    return out


async def test_live_client_streams_the_reply_and_returns_tokens_and_ttft():
    c, _ = live({"a": (['{"reply": "Ho', 'la Ana", "name": null,', ' "intent": "sales"}'],)})
    sink = streaming.register("intake:w1:v")
    try:
        r = await c.complete_json(task="intake", system="s", user="u", key="intake:w1:v")
    finally:
        streaming.unregister("intake:w1:v")
    assert r.data["reply"] == "Hola Ana" and (r.tokens_in, r.tokens_out) == (12, 7)
    assert "".join(t for k, t in drain(sink) if k == "delta") == "Hola Ana"
    assert r.latency_ms >= 0 and r.ttft_ms >= 0


async def test_not_streamed_when_nobody_listens_and_for_other_tasks():
    class Plain:  # create(stream=...) must not be used
        calls = []

        def __init__(self):
            self.chat = type("C", (), {"completions": self})()

        async def create(self, **kw):
            assert "stream" not in kw
            return type("R", (), {"choices": [type("M", (), {"message": type("X", (), {"content": '{"a": 1}'})()})()],
                                  "usage": type("U", (), {"prompt_tokens": 1, "completion_tokens": 1})()})()

    c = LiveClient(Settings(llm_model="a", llm_api_key="x"), client=Plain())
    assert (await c.complete_json(task="intake", system="s", user="u", key="nobody-listens")).data == {"a": 1}
    sink = streaming.register("k-extract")
    try:
        await c.complete_json(task="extraction", system="s", user="u", key="k-extract")
    finally:
        streaming.unregister("k-extract")
    assert drain(sink) == []


async def test_failover_mid_stream_resets_the_preview_and_the_backup_answers():
    c, stub = live({"a": (['{"reply": "Parc'], 1), "b": (['{"reply": "Completo", "intent": "sales"}'],)})
    sink = streaming.register("k")
    try:
        r = await c.complete_json(task="intake", system="s", user="u", key="k")
    finally:
        streaming.unregister("k")
    kinds = [k for k, _ in drain(sink)]
    assert r.model == "b" and stub.calls == ["a", "b"] and "reset" in kinds


def test_stream_endpoint_ends_with_the_stored_conversation():
    repo = Repo(":memory:")
    seed(repo, DATA)
    app = create_app(Settings(), repo=repo, llm=FakeClient())
    with TestClient(app) as client:
        body = {"wa_id": "5215555500001", "to_number": "13055550300", "text": "Hola", "referral_ref": "W-NORTENA"}
        r = client.post("/api/simulate/stream", json=body)
        events = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    assert events[-1]["type"] == "final"
    roles = [m["role"] for m in events[-1]["conversation"]["messages"]]
    assert roles == ["lead", "ai"]  # fake mode: nothing streamed, the template reply is in the final event


def test_latency_percentiles_per_model():
    repo = Repo(":memory:")
    for i, ms in enumerate([100, 200, 300, 400, 1000]):
        repo.record_llm_call(call_key=f"k{i}", conv_id=None, task="intake", model="m1", tokens_in=1, tokens_out=1,
                             cached=False, fallback_reason=None, latency_ms=ms, ttft_ms=ms // 4)
    repo.record_llm_call(call_key="fake", conv_id=None, task="intake", model="fake", tokens_in=0, tokens_out=0,
                         cached=False, fallback_reason=None)  # 0 ms: not a real call, ignored
    out = llm_latency(repo)
    m1 = out["by_model"][0]
    assert (m1["model"], m1["calls"], m1["p50_ms"], m1["p95_ms"], m1["max_ms"]) == ("m1", 5, 300, 1000, 1000)
    assert m1["ttft_p50_ms"] == 75


def test_old_databases_get_the_latency_columns(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE llm_calls (call_key TEXT PRIMARY KEY, conv_id TEXT, task TEXT, model TEXT, "
               "tokens_in INTEGER, tokens_out INTEGER, cached INTEGER, fallback_reason TEXT)")
    db.commit()
    db.close()
    repo = Repo(path)
    assert {"latency_ms", "ttft_ms"} <= {r[1] for r in repo.db.execute("PRAGMA table_info(llm_calls)")}
