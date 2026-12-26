"""Composition root shared by the API, the worker and the MCP server."""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import timedelta
from typing import Any

from langgraph.checkpoint.mongodb import MongoDBSaver
from pymongo import MongoClient
from redis.asyncio import Redis

from app.agent.graph import AgentGraph
from app.agent.tools import MediaTools
from app.core.config import Settings
from app.core.errors import ProviderError
from app.core.logging import configure_logging
from app.db.repositories import (
    ApprovalRepository,
    ConversationRepository,
    Database,
    MediaRepository,
    MessageRepository,
    SegmentRepository,
    ThumbnailRepository,
)
from app.models.domain import utcnow
from app.services.actions import ActionExecutor
from app.services.cache import Cache
from app.services.export import ExportService
from app.services.ingestion import IngestionService
from app.services.llm.factory import Providers, build_providers
from app.services.media.processor import MediaProcessor
from app.services.media.staging import Staging
from app.services.questions import QuestionService
from app.services.queue import JobQueue
from app.services.retrieval.retriever import HybridIndex

log = logging.getLogger(__name__)

HEARTBEAT_KEY = "worker:heartbeat"


class Container:
    def __init__(
        self,
        settings: Settings,
        *,
        providers: Providers | None = None,
        redis: Redis | None = None,
    ) -> None:
        self.settings = settings
        configure_logging(settings.log_level)
        self.providers = providers or build_providers(settings)
        self.db = Database(settings.mongo_url, settings.mongo_db)
        self.redis = redis or Redis.from_url(settings.redis_url)
        self.cache = Cache(self.redis, namespace=f"mma:{settings.mongo_db}")
        self.queue = JobQueue(
            self.redis, settings.job_timeout_seconds, f"mma:{settings.mongo_db}:jobs"
        )
        self.staging = Staging(
            settings.staging_dir, settings.max_upload_bytes, settings.staging_ttl_seconds
        )

        self.conversations = ConversationRepository(self.db)
        self.messages = MessageRepository(self.db)
        self.media = MediaRepository(self.db)
        self.segments = SegmentRepository(self.db)
        self.thumbnails = ThumbnailRepository(self.db)
        self.approvals = ApprovalRepository(self.db)

        # LangGraph's Mongo saver uses a synchronous client of its own.
        self._checkpoint_client: MongoClient = MongoClient(settings.mongo_url)
        self.checkpointer = MongoDBSaver(self._checkpoint_client, db_name=settings.mongo_db)

        self.processor = MediaProcessor(
            settings,
            self.providers,
            self.media,
            self.segments,
            self.thumbnails,
            self.conversations,
            self.staging,
        )
        self.index = HybridIndex(settings, self.segments, self.providers.embedder, self.cache)
        self.tools = MediaTools(self.index, self.segments)
        self.actions = ActionExecutor(
            self.conversations,
            self.messages,
            self.media,
            self.segments,
            self.thumbnails,
            self.approvals,
            self.staging,
            self.checkpointer,
            self.cache,
        )
        self.agent = AgentGraph(
            settings,
            self.providers,
            self.tools,
            self.conversations,
            self.messages,
            self.media,
            self.approvals,
            self.actions,
            self.cache,
            self.checkpointer,
        )
        self.questions = QuestionService(
            self.agent,
            self.conversations,
            self.messages,
            self.media,
            self.approvals,
            self.cache,
        )
        self.exports = ExportService(self.conversations, self.messages, self.media, self.approvals)
        self.ingestion = IngestionService(
            settings, self.conversations, self.media, self.staging, self.dispatch
        )

        self._access_problem: str | None = None
        self._inline_tasks: set[asyncio.Task] = set()
        self._inline_slots = asyncio.Semaphore(settings.worker_concurrency)

    async def startup(self) -> None:
        await self.db.ensure_indexes()
        self.staging.sweep()
        await self.queue.ensure_group()
        stale = utcnow() - timedelta(minutes=2)
        if count := await self.approvals.fail_interrupted(stale):
            log.warning("marked interrupted approvals as failed", extra={"count": count})

    async def dispatch(self, media_id: str) -> None:
        if self.settings.worker_mode == "queue":
            await self.queue.enqueue(media_id)
            return

        async def run() -> None:
            async with self._inline_slots:
                await self.processor.process(media_id)

        task = asyncio.create_task(run())
        self._inline_tasks.add(task)
        task.add_done_callback(self._inline_tasks.discard)

    async def drain(self) -> None:
        """Wait for inline jobs (used by tests and shutdown)."""
        while self._inline_tasks:
            await asyncio.gather(*list(self._inline_tasks), return_exceptions=True)

    async def health(self) -> dict[str, Any]:
        async def check(probe: Any) -> bool:
            try:
                await asyncio.wait_for(probe(), 3)
                return True
            except Exception:
                return False

        mongo, redis = await asyncio.gather(check(self.db.ping), check(self.redis.ping))
        worker = self.settings.worker_mode == "inline" or bool(
            redis and await self.redis.exists(self.cache.key(HEARTBEAT_KEY))
        )
        checks = {
            "mongodb": mongo,
            "redis": redis,
            "ffmpeg": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
            "worker": worker,
        }
        return {"status": "ok" if all(checks.values()) else "degraded", "checks": checks}

    def provider_problems(self) -> list[str]:
        """Setup faults, reported up front instead of on the first upload."""
        if self.settings.llm_provider == "gemini" and not self.settings.gemini_api_key:
            return ["No Gemini API key is set."]
        return [self._access_problem] if self._access_problem else []

    async def verify_provider(self) -> None:
        if self.providers.verify is None:
            return
        try:
            await asyncio.wait_for(self.providers.verify(), 10)
            self._access_problem = None
        except ProviderError as exc:
            self._access_problem = exc.message
        except TimeoutError:
            self._access_problem = "Gemini could not be reached. Check the network connection."

    async def shutdown(self) -> None:
        for task in self._inline_tasks:
            task.cancel()
        await asyncio.gather(*self._inline_tasks, return_exceptions=True)
        self._checkpoint_client.close()
        await self.db.close()
        await self.redis.aclose()
