"""Ingestion job queue on Redis Streams.

A job is acknowledged only after it finishes. While it runs, its worker keeps
touching it; one that stops being touched belonged to a dead worker and is taken
over by another. Live jobs are never stolen.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

log = logging.getLogger(__name__)

Handler = Callable[[str], Awaitable[None]]

_GROUP = "ingesters"
_MAX_DELIVERIES = 5


async def _slot_or_stop(slots: asyncio.Semaphore, stop: asyncio.Event) -> bool:
    """Wait for a free slot, but give up as soon as shutdown is requested."""
    slot = asyncio.ensure_future(slots.acquire())
    stopping = asyncio.ensure_future(stop.wait())
    await asyncio.wait({slot, stopping}, return_when=asyncio.FIRST_COMPLETED)
    stopping.cancel()
    if stop.is_set():
        if slot.done():
            slots.release()
        slot.cancel()
        return False
    return True


class JobQueue:
    def __init__(
        self,
        redis: Redis,
        job_timeout_seconds: int,
        stream: str = "mma:jobs:ingest",
        *,
        touch_seconds: float = 10,
        abandoned_seconds: float = 45,
    ) -> None:
        self.redis, self.job_timeout, self.stream = redis, job_timeout_seconds, stream
        self.touch_seconds, self.abandoned_seconds = touch_seconds, abandoned_seconds

    async def enqueue(self, media_id: str) -> None:
        await self.redis.xadd(self.stream, {"media_id": media_id})

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(self.stream, _GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def _touch(self, consumer: str, message_id: Any) -> None:
        while True:
            await asyncio.sleep(self.touch_seconds)
            await self.redis.xclaim(self.stream, _GROUP, consumer, 0, [message_id], justid=True)

    async def _abandoned(self, consumer: str) -> list:
        claimed = await self.redis.xautoclaim(
            self.stream,
            _GROUP,
            consumer,
            min_idle_time=int(self.abandoned_seconds * 1000),
            count=20,
        )
        entries = []
        for message_id, fields in (e for e in list(claimed)[1] if e[1]):  # type: ignore[index]
            pending = await self.redis.xpending_range(
                self.stream, _GROUP, message_id, message_id, 1
            )
            if pending and int(pending[0]["times_delivered"]) > _MAX_DELIVERIES:
                log.error("job abandoned after repeated failures")
                await self.redis.xack(self.stream, _GROUP, message_id)
                await self.redis.xdel(self.stream, message_id)
            else:
                entries.append((message_id, fields))
        return entries

    async def consume(self, handler: Handler, concurrency: int, stop: asyncio.Event) -> None:
        await self.ensure_group()
        consumer = f"{socket.gethostname()}-{os.getpid()}-{id(self)}"
        slots = asyncio.Semaphore(concurrency)
        running: set[asyncio.Task] = set()

        async def run(message_id: Any, fields: dict) -> None:
            media_id = (fields.get(b"media_id") or fields.get("media_id") or b"").decode()
            keepalive = asyncio.create_task(self._touch(consumer, message_id))
            try:
                # The handler enforces the job timeout itself; this is only a backstop.
                await asyncio.wait_for(handler(media_id), self.job_timeout + 60)
                await self.redis.xack(self.stream, _GROUP, message_id)
                await self.redis.xdel(self.stream, message_id)
            except asyncio.CancelledError:
                raise  # left pending for another worker
            except Exception:
                # Not acknowledged: it is retried once it looks abandoned.
                log.exception("job crashed", extra={"media_id": media_id})
            finally:
                keepalive.cancel()
                slots.release()

        backlog: list = []
        next_reclaim = 0.0
        while not stop.is_set() and await _slot_or_stop(slots, stop):
            if not backlog and time.monotonic() >= next_reclaim:
                backlog = await self._abandoned(consumer)
                next_reclaim = time.monotonic() + self.abandoned_seconds / 3
            if backlog:
                message_id, fields = backlog.pop(0)
            else:
                reply = await self.redis.xreadgroup(
                    _GROUP, consumer, {self.stream: ">"}, count=1, block=1000
                )
                if not reply:
                    slots.release()
                    continue
                message_id, fields = list(reply)[0][1][0]  # type: ignore
            task = asyncio.create_task(run(message_id, fields))
            running.add(task)
            task.add_done_callback(running.discard)
        for task in running:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*running, return_exceptions=True)
