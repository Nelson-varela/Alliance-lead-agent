"""In-process event queue (DECISIONS D11).

Events go to K asyncio queues partitioned by hash(wa_id): one contact is always processed in order while
different contacts run concurrently. It is NOT durable. To use SQS/Redis in production, replace this class
(and persist the raw event before answering 202); nothing else changes.
"""

from __future__ import annotations

import asyncio
import zlib
from typing import Any

from leads_agent.service.process_event import Ctx, process_event

PARTITIONS = 32  # one slow LLM call (~1-3 s) blocks only its own partition; measured: 500 people writing at once, 16 -> max 77 s


class Dispatcher:
    def __init__(self, ctx: Ctx, partitions: int = PARTITIONS):
        self._ctx = ctx
        self._partitions = partitions
        self._queues: list[asyncio.Queue] = []
        self._workers: list[asyncio.Task] = []

    def start(self) -> None:
        self._queues = [asyncio.Queue() for _ in range(self._partitions)]
        self._workers = [asyncio.create_task(self._work(q)) for q in self._queues]

    def stop(self) -> None:
        for task in self._workers:
            task.cancel()

    def submit(self, event: dict[str, Any]) -> asyncio.Future:
        """Queue one event; the returned future resolves with the processing Result."""
        future = asyncio.get_running_loop().create_future()
        partition = zlib.crc32(event["from_wa_id"].encode()) % self._partitions
        self._queues[partition].put_nowait((event, future))
        return future

    async def _work(self, queue: asyncio.Queue) -> None:
        while True:
            event, future = await queue.get()
            try:
                future.set_result(await process_event(self._ctx, event))
            except Exception as exc:  # noqa: BLE001 - a poison event must not kill the partition
                future.set_exception(exc)
            finally:
                queue.task_done()
