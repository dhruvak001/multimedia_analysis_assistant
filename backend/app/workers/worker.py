"""Background ingestion worker: `python -m app.workers.worker`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from app.container import HEARTBEAT_KEY, Container
from app.core.config import get_settings

log = logging.getLogger(__name__)


async def _heartbeat(container: Container, stop: asyncio.Event) -> None:
    ticks = 0
    while not stop.is_set():
        await container.redis.set(container.cache.key(HEARTBEAT_KEY), "1", ex=30)
        if ticks % 60 == 0:
            container.staging.sweep()
        ticks += 1
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 10)


async def main() -> None:
    container = Container(get_settings())
    await container.startup()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    log.info("worker started", extra={"concurrency": container.settings.worker_concurrency})
    try:
        await asyncio.gather(
            _heartbeat(container, stop),
            container.queue.consume(
                container.processor.process, container.settings.worker_concurrency, stop
            ),
        )
    finally:
        await container.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
