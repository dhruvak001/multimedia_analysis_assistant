from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.services.queue import JobQueue
from tests.integration.conftest import REDIS_URL

pytestmark = pytest.mark.integration


@pytest.fixture
async def redis(database_name: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(REDIS_URL)
    yield client
    await client.aclose()


def make_queue(redis: Redis, stream: str) -> JobQueue:
    return JobQueue(redis, 30, stream, touch_seconds=0.1, abandoned_seconds=0.5)


async def _until(condition, seconds: float = 8) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.05)


async def test_a_second_worker_does_not_steal_a_running_job(redis: Redis) -> None:
    stream = f"t:{uuid4().hex}"
    first, second = make_queue(redis, stream), make_queue(redis, stream)
    started: list[str] = []
    release, stop = asyncio.Event(), asyncio.Event()

    async def slow(media_id: str) -> None:
        started.append(media_id)
        await release.wait()

    await first.ensure_group()
    await first.enqueue("a")
    one = asyncio.create_task(first.consume(slow, 1, stop))
    await _until(lambda: started)
    two = asyncio.create_task(second.consume(slow, 1, stop))
    await asyncio.sleep(1.5)  # well past the abandonment window
    assert started == ["a"]
    release.set()
    stop.set()
    await asyncio.gather(one, two)
    await redis.delete(stream)


async def test_a_job_from_a_dead_worker_is_finished_by_another(redis: Redis) -> None:
    stream = f"t:{uuid4().hex}"
    first, second = make_queue(redis, stream), make_queue(redis, stream)
    started: list[str] = []
    stop_first, stop_second = asyncio.Event(), asyncio.Event()

    async def hang(media_id: str) -> None:
        started.append(media_id)
        await asyncio.Event().wait()

    await first.ensure_group()
    await first.enqueue("a")
    dead = asyncio.create_task(first.consume(hang, 1, stop_first))
    await _until(lambda: started)
    stop_first.set()  # shuts down mid-job without acknowledging it
    await dead

    done: list[str] = []

    async def finish(media_id: str) -> None:
        done.append(media_id)

    alive = asyncio.create_task(second.consume(finish, 1, stop_second))
    await _until(lambda: done)
    assert done == ["a"]
    stop_second.set()
    await alive
    assert await redis.xlen(stream) == 0
    await redis.delete(stream)
