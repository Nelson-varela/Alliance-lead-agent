"""LLM access. The ONLY Protocol in the codebase, because it is the one dependency that is really swapped:

- LiveClient      -> any OpenAI-compatible endpoint (Alibaba Qwen by default), async, JSON mode.
- RecordedClient  -> replays saved responses keyed by `key` (determinism + no API key for reviewers).
- FakeClient      -> no-op for the intake task; the regex baseline in core/signals.py does the work.

Every call returns an LLMResponse with token counts so cost per conversation can be computed.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from leads_agent.config import Settings, get_settings
from leads_agent.llm.streaming import ReplyExtractor, StreamSink, sink_for


class LLMError(Exception):
    """Timeout, rate limit, transport error or unparseable output. Callers fall back to a template."""


@dataclass
class LLMResponse:
    data: dict[str, Any]
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0  # wall time of the call that answered (includes same-model network retries)
    ttft_ms: int = 0  # time to first streamed token (0 when not streamed)
    model: str = ""
    cached: bool = False


class LLMClient(Protocol):
    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        """Return a parsed JSON object. `key` identifies the call for recording/replay."""
        ...


def _parse_json(text: str) -> dict[str, Any]:
    """Models sometimes wrap JSON in ```json fences or add prose; take the outermost object."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("no JSON object in model output") from None
        try:
            obj = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError(f"invalid JSON from model: {exc}") from exc
    if not isinstance(obj, dict):
        raise LLMError("model output is not a JSON object")
    return obj


def _is_network_error(exc: Exception) -> bool:
    """DNS failure, refused/reset connection. NOT the model's fault (a timeout is handled separately),
    so it must not put a model on cooldown: retry the same model first."""
    from openai import APIConnectionError, APITimeoutError

    return isinstance(exc, APIConnectionError) and not isinstance(exc, APITimeoutError)


def _cooldown_kind(exc: Exception) -> str:
    """'long' = this model will keep failing (quota 403, unsupported 400/404, bad key 401): skip it for a while.
    'short' = probably temporary (429, 5xx, timeout, dropped connection): skip it briefly."""
    from openai import APIStatusError

    if isinstance(exc, APIStatusError) and exc.status_code in (400, 401, 403, 404):
        return "long"
    return "short"


class LiveClient:
    """OpenAI-compatible chat completions with AUTOMATIC FALLBACK across models.

    Models are tried in order: `llm_model`, then `llm_fallback_models`. A model that fails is put on a
    cooldown (long for quota/unsupported, short for transient errors) so the next calls go straight to the
    healthy one instead of paying a failed request each time. The model that answered is returned in
    `LLMResponse.model`. Only when EVERY model fails does the caller see an LLMError (and use its template).
    """

    def __init__(self, settings: Settings, client: Any = None):
        if client is None:
            from openai import (
                AsyncOpenAI,  # imported lazily so fake/recorded modes need no network libs
            )

            if not settings.llm_api_key:
                raise LLMError("LEADS_LLM_API_KEY is empty; use LEADS_LLM_MODE=fake or recorded")
            client = AsyncOpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                timeout=settings.llm_timeout_s,
                max_retries=0,  # we own the retry policy: next model, then template
            )
        self._client = client
        self._models = [settings.llm_model, *[m for m in settings.llm_fallback_models if m != settings.llm_model]]
        self._disable_thinking = settings.llm_disable_thinking
        self._cooldown = {"long": settings.llm_quota_cooldown_s, "short": settings.llm_transient_cooldown_s}
        self._down_until: dict[str, float] = {}
        self._clock = time.monotonic
        self._net_retries = settings.llm_network_retries
        self._sleep = asyncio.sleep  # injectable so tests do not wait

    def _candidates(self) -> list[str]:
        now = self._clock()
        healthy = [m for m in self._models if self._down_until.get(m, 0) <= now]
        # Everything cooling down: try them all anyway (soonest-to-recover first) rather than giving up.
        return healthy or sorted(self._models, key=lambda m: self._down_until.get(m, 0))

    def _extra_for(self, model: str) -> dict[str, Any] | None:
        # `enable_thinking` is a Qwen parameter; other providers may reject it with a 400.
        return {"enable_thinking": False} if self._disable_thinking and model.lower().startswith("qwen") else None

    async def _stream(self, model: str, system: str, user: str, sink: StreamSink) -> tuple[Any, dict[str, Any], int]:
        """Streamed request: forwards the "reply" text to `sink` as it arrives; returns (usage holder, data, ttft_ms)."""
        t0 = time.perf_counter()
        stream = await self._client.chat.completions.create(
            model=model, temperature=0, extra_body=self._extra_for(model),
            response_format={"type": "json_object"}, stream=True, stream_options={"include_usage": True},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
        extractor, text, usage, ttft = ReplyExtractor(), [], None, 0
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if not chunk.choices:
                continue
            piece = chunk.choices[0].delta.content or ""
            if piece:
                if not ttft:
                    ttft = int((time.perf_counter() - t0) * 1000)
                text.append(piece)
                sink.delta(extractor.feed(piece))
        holder = type("Streamed", (), {"usage": usage})()
        return holder, _parse_json("".join(text)), ttft

    async def _call(self, model: str, system: str, user: str, sink: StreamSink | None = None) -> tuple[Any, dict[str, Any], int]:
        """One request to one model; transient NETWORK errors are retried on the same model first."""
        for attempt in range(self._net_retries + 1):
            try:
                if sink is not None:
                    return await self._stream(model, system, user, sink)
                resp = await self._client.chat.completions.create(
                    model=model,
                    temperature=0,
                    extra_body=self._extra_for(model),
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                )
                return resp, _parse_json(resp.choices[0].message.content or ""), 0
            except Exception as exc:
                if _is_network_error(exc) and attempt < self._net_retries:
                    await self._sleep(0.3 * (attempt + 1))  # DNS blips clear in well under a second
                    continue
                raise
        raise AssertionError("unreachable")

    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        errors: list[str] = []
        sink = sink_for(key) if task == "intake" else None  # stream only when the UI is listening
        for model in self._candidates():
            started = time.perf_counter()
            try:
                resp, data, ttft = await self._call(model, system, user, sink)
            except Exception as exc:
                if sink is not None:
                    sink.reset()  # the next model starts the preview over
                errors.append(f"{model}: {type(exc).__name__}")
                if not _is_network_error(exc):  # a network failure says nothing about the model
                    kind = "short" if isinstance(exc, LLMError) else _cooldown_kind(exc)
                    self._down_until[model] = self._clock() + self._cooldown[kind]
                continue
            usage = resp.usage
            return LLMResponse(
                data=data,
                tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
                tokens_out=getattr(usage, "completion_tokens", 0) or 0,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ttft_ms=ttft,
                model=model,
            )
        raise LLMError("all models failed: " + "; ".join(errors))


class RecordingClient:
    """Wraps another client and appends every response to a JSON file (used when llm_record=true)."""

    def __init__(self, inner: LLMClient, path: Path):
        self._inner, self._path = inner, path
        self._store: dict[str, Any] = json.loads(path.read_text("utf-8")) if path.exists() else {}

    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        resp = await self._inner.complete_json(task=task, system=system, user=user, key=key)
        self._store[key] = {
            "data": resp.data,
            "tokens_in": resp.tokens_in,
            "tokens_out": resp.tokens_out,
            "model": resp.model,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._store, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")
        return resp


class RecordedClient:
    """Replays recorded responses; on a miss it falls back to `fallback` (normally FakeClient)."""

    def __init__(self, path: Path, fallback: LLMClient):
        self._store: dict[str, Any] = json.loads(path.read_text("utf-8")) if path.exists() else {}
        self._fallback = fallback

    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        hit = self._store.get(key)
        if hit is None:
            return await self._fallback.complete_json(task=task, system=system, user=user, key=key)
        return LLMResponse(
            data=hit["data"],
            tokens_in=hit.get("tokens_in", 0),
            tokens_out=hit.get("tokens_out", 0),
            model=hit.get("model", "recorded"),
            cached=True,
        )


@dataclass
class FakeClient:
    """Offline stand-in: adds nothing to the intake. The deterministic baseline in core/signals.py
    (regex name / email / language / support) then does all the work, exactly as it does when the real
    LLM times out. This is what makes replay and the golden test run without an API key."""

    calls: list[str] = field(default_factory=list)

    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        self.calls.append(key)
        if task != "intake":
            raise LLMError(f"FakeClient only implements the 'intake' task, got {task!r}")
        return LLMResponse(
            data={"reply": "", "name": None, "intent": "other"},
            model="fake",
        )


@dataclass
class SlowFakeClient(FakeClient):
    """FakeClient that takes `latency_s` per call: for load tests that want a realistic model delay at no cost."""

    latency_s: float = 2.0

    async def complete_json(self, *, task: str, system: str, user: str, key: str) -> LLMResponse:
        await asyncio.sleep(self.latency_s)
        resp = await super().complete_json(task=task, system=system, user=user, key=key)
        resp.model = "simulated (load test)"  # shown apart from real models in the cost panel
        return resp


def build_client(settings: Settings | None = None) -> LLMClient:
    s = settings or get_settings()
    fake = FakeClient()
    if s.llm_mode == "fake":
        return fake
    if s.llm_mode == "recorded":
        return RecordedClient(s.recordings_path, fallback=fake)
    live: LLMClient = LiveClient(s)
    return RecordingClient(live, s.recordings_path) if s.llm_record else live
