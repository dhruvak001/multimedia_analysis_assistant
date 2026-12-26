"""Redis: caching, request deduplication, per-conversation locks and rate limits."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from redis.asyncio import Redis

from app.core.errors import ConflictError, RateLimitError

_RELEASE = (
    "if redis.call('get',KEYS[1])==ARGV[1] then return redis.call('del',KEYS[1]) end return 0"
)


class Cache:
    def __init__(self, redis: Redis, namespace: str = "mma") -> None:
        self.redis, self.namespace = redis, namespace

    def key(self, name: str) -> str:
        return f"{self.namespace}:{name}"

    async def get_json(self, name: str) -> Any | None:
        value = await self.redis.get(self.key(name))
        return None if value is None else json.loads(value)

    async def set_json(self, name: str, value: Any, ttl: int) -> None:
        await self.redis.set(self.key(name), json.dumps(value), ex=ttl)

    async def delete_prefix(self, prefix: str) -> None:
        keys = [k async for k in self.redis.scan_iter(match=f"{self.key(prefix)}*")]
        if keys:
            await self.redis.delete(*keys)

    @asynccontextmanager
    async def lock(self, name: str, ttl: int, busy_message: str) -> AsyncIterator[None]:
        """Held for as long as the block runs; expires soon after a crash."""
        key, token = self.key(f"lock:{name}"), uuid4().hex
        if not await self.redis.set(key, token, nx=True, ex=ttl):
            raise ConflictError(busy_message)

        async def refresh() -> None:
            while True:
                await asyncio.sleep(ttl / 3)
                await self.redis.expire(key, ttl)

        refresher = asyncio.create_task(refresh())
        try:
            yield
        finally:
            refresher.cancel()
            await self.redis.eval(_RELEASE, 1, key, token)  # type: ignore[misc]

    async def rate_limit(self, client: str, action: str, per_minute: int) -> None:
        if per_minute <= 0:
            return
        key = self.key(f"rate:{action}:{client}:{int(time.time() // 60)}")
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, 90)
            count, _ = await pipe.execute()
        if count > per_minute:
            raise RateLimitError("Too many requests. Please wait a minute and try again.")
