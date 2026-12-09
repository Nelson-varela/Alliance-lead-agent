"""Automatic model fallback: if the main model is out of quota or down, the next one answers,
and a dead model is not hammered on every call."""

import httpx
import openai
import pytest

from leads_agent.config import Settings
from leads_agent.llm.client import LiveClient, LLMError


def status_error(cls, code: int):
    req = httpx.Request("POST", "http://x/v1/chat/completions")
    return cls("boom", response=httpx.Response(code, request=req), body=None)


class Msg:
    def __init__(self, content):
        self.message = type("M", (), {"content": content})()


class Completion:
    def __init__(self, content='{"ok": true}'):
        self.choices = [Msg(content)]
        self.usage = type("U", (), {"prompt_tokens": 10, "completion_tokens": 2})()


class StubClient:
    """Mimics AsyncOpenAI: .chat.completions.create(model=...). `behaviour[model]` is a value or exception."""

    def __init__(self, behaviour):
        self.behaviour, self.calls, self.extra = behaviour, [], {}
        self.chat = type("C", (), {"completions": self})()

    async def create(self, *, model, extra_body=None, **kw):
        self.calls.append(model)
        self.extra[model] = extra_body
        b = self.behaviour[model]
        if isinstance(b, Exception):
            raise b
        return Completion(b)


def make(behaviour, models=("main", "backup1", "backup2")) -> tuple[LiveClient, StubClient, list[float]]:
    stub = StubClient(behaviour)
    s = Settings(llm_model=models[0], llm_fallback_models=models[1:], llm_api_key="x")
    client = LiveClient(s, client=stub)
    t = [0.0]
    client._clock = lambda: t[0]  # controllable time for cooldown tests

    async def no_sleep(_):  # do not actually wait between network retries
        return None

    client._sleep = no_sleep
    return client, stub, t


async def call(c: LiveClient):
    return await c.complete_json(task="t", system="s", user="u", key="k")


async def test_main_model_is_used_when_healthy():
    c, stub, _ = make({"main": '{"a": 1}', "backup1": '{"a": 2}', "backup2": '{"a": 3}'})
    r = await call(c)
    assert (r.model, r.data, stub.calls) == ("main", {"a": 1}, ["main"])
    assert (r.tokens_in, r.tokens_out) == (10, 2)


async def test_quota_exhausted_falls_back_to_the_next_model():
    c, stub, _ = make({"main": status_error(openai.PermissionDeniedError, 403), "backup1": '{"a": 2}', "backup2": "{}"})
    r = await call(c)
    assert r.model == "backup1" and stub.calls == ["main", "backup1"]


async def test_dead_model_is_skipped_on_the_next_calls_then_retried_after_cooldown():
    c, stub, t = make({"main": status_error(openai.PermissionDeniedError, 403), "backup1": '{"a": 2}', "backup2": "{}"})
    await call(c)
    await call(c)
    assert stub.calls == ["main", "backup1", "backup1"]  # second call did not touch the dead model
    t[0] += 601  # quota cooldown (600 s) over: main gets another chance
    await call(c)
    assert stub.calls[-2:] == ["main", "backup1"]


async def test_transient_errors_cool_down_briefly():
    c, stub, t = make({"main": status_error(openai.RateLimitError, 429), "backup1": '{"a": 2}', "backup2": "{}"})
    await call(c)
    t[0] += 21  # transient cooldown is 20 s
    await call(c)
    assert stub.calls == ["main", "backup1", "main", "backup1"]


async def test_connection_error_and_bad_json_also_fall_through():
    c, stub, _ = make({"main": openai.APIConnectionError(request=httpx.Request("POST", "http://x")),
                       "backup1": "this is not json", "backup2": '{"a": 3}'})
    r = await call(c)
    assert r.model == "backup2"
    assert stub.calls == ["main", "main", "main", "backup1", "backup2"]  # network: 1 try + 2 retries, then next


async def test_all_models_failing_raises_so_callers_use_the_template():
    err = status_error(openai.PermissionDeniedError, 403)
    c, _, _ = make({"main": err, "backup1": err, "backup2": err})
    with pytest.raises(LLMError, match="all models failed"):
        await call(c)


async def test_when_everything_is_cooling_down_it_still_tries():
    c, stub, t = make({"main": status_error(openai.RateLimitError, 429), "backup1": status_error(openai.RateLimitError, 429),
                       "backup2": '{"a": 3}'})
    await call(c)
    t[0] += 1  # everything but backup2 is cooling; backup2 is healthy and answers directly
    r = await call(c)
    assert r.model == "backup2"


async def test_thinking_flag_is_sent_only_to_qwen_models():
    c, stub, _ = make({"qwen-x": status_error(openai.PermissionDeniedError, 403), "deepseek-y": '{"a": 1}'},
                       models=("qwen-x", "deepseek-y"))
    await call(c)
    assert stub.extra["qwen-x"] == {"enable_thinking": False}
    assert stub.extra["deepseek-y"] is None  # some providers reject the parameter with a 400


def net_error():
    return openai.APIConnectionError(request=httpx.Request("POST", "http://x"))


class Flaky(StubClient):
    """Fails `n` times with a network error, then works (a DNS blip)."""

    def __init__(self, n):
        super().__init__({"main": '{"ok": true}', "backup1": "{}"})
        self.left = n

    async def create(self, *, model, extra_body=None, **kw):
        if self.left > 0:
            self.left -= 1
            self.calls.append(model)
            raise net_error()
        return await super().create(model=model, extra_body=extra_body, **kw)


async def test_dns_blip_is_retried_on_the_same_model_without_cooldown():
    stub = Flaky(2)
    c = LiveClient(Settings(llm_model="main", llm_fallback_models=("backup1",), llm_api_key="x"), client=stub)

    async def no_sleep(_):
        return None

    c._sleep = no_sleep
    r = await call(c)
    assert r.model == "main"  # did NOT fall over to the backup for a network hiccup
    assert stub.calls == ["main", "main", "main"]


async def test_network_failure_that_never_recovers_does_not_poison_the_cooldowns():
    c, stub, _ = make({"main": net_error(), "backup1": net_error(), "backup2": net_error()})
    with pytest.raises(LLMError):
        await call(c)
    assert c._down_until == {}  # nothing was blamed on the models: the next call tries main again


async def test_timeout_moves_to_the_next_model():
    req = httpx.Request("POST", "http://x")
    c, stub, _ = make({"main": openai.APITimeoutError(request=req), "backup1": '{"a": 2}', "backup2": "{}"})
    r = await call(c)
    assert r.model == "backup1" and stub.calls == ["main", "backup1"]  # no same-model retry for a slow model
