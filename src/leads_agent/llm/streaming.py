"""Token streaming of the intake reply (simulator UI only).

The intake model answers with a JSON object ({"reply": "...", "name": ...}). A user should not see raw JSON,
so `ReplyExtractor` reads the stream as it arrives and yields only the characters of the "reply" string.

Guardrails still run on the COMPLETE reply before it is stored/"sent" (DECISIONS D3, D18). The streamed text is a
live preview: if a guardrail rejects the reply, the UI replaces the preview with the template (the `final` event).

A sink is registered per call key (`intake:<wamid>:<prompt_version>`) so the orchestrator and the LLM Protocol do
not change: LiveClient asks `sink_for(key)` and streams only when somebody is listening.
"""

from __future__ import annotations

import asyncio
from typing import Any

_SINKS: dict[str, StreamSink] = {}


class StreamSink:
    """Collects ("delta", text) / ("reset", "") events for one call; the API reads them from `queue`."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.streamed = False

    def delta(self, text: str) -> None:
        if text:
            self.streamed = True
            self.queue.put_nowait(("delta", text))

    def reset(self) -> None:  # a model failed half-way: the next one starts the reply over
        if self.streamed:
            self.streamed = False
            self.queue.put_nowait(("reset", ""))


def register(key: str) -> StreamSink:
    sink = _SINKS[key] = StreamSink()
    return sink


def unregister(key: str) -> None:
    _SINKS.pop(key, None)


def sink_for(key: str) -> StreamSink | None:
    return _SINKS.get(key)


_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", '"': '"', "\\": "\\", "/": "/"}


class ReplyExtractor:
    """Incremental reader: feed JSON text chunks, get back the newly available part of the "reply" value."""

    _KEY = '"reply"'

    def __init__(self) -> None:
        self._buf = ""
        self._pos = -1  # index just after the opening quote of the reply value, once found
        self._done = False
        self._pending_escape = ""  # an escape sequence split across two chunks

    def feed(self, chunk: str) -> str:
        if self._done:
            return ""
        self._buf += chunk
        if self._pos < 0:
            k = self._buf.find(self._KEY)
            if k < 0:
                return ""
            i = k + len(self._KEY)
            while i < len(self._buf) and self._buf[i] in " \t\r\n:":
                i += 1
            if i >= len(self._buf):
                return ""
            if self._buf[i] != '"':  # "reply": null / not a string
                self._done = True
                return ""
            self._pos = i + 1
        out: list[str] = []
        i = self._pos
        buf = self._buf
        while i < len(buf):
            ch = buf[i]
            if ch == "\\":
                if i + 1 >= len(buf):
                    break  # wait for the next chunk
                nxt = buf[i + 1]
                if nxt == "u":
                    if i + 6 > len(buf):
                        break
                    try:
                        out.append(chr(int(buf[i + 2 : i + 6], 16)))
                    except ValueError:
                        pass
                    i += 6
                    continue
                out.append(_ESC.get(nxt, nxt))
                i += 2
                continue
            if ch == '"':
                self._done = True
                i += 1
                break
            out.append(ch)
            i += 1
        self._pos = i
        return "".join(out)


def sink_info() -> dict[str, Any]:  # for tests / debugging
    return {"open": list(_SINKS)}
