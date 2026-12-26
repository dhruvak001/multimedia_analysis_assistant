"""Runs one ingestion job: extract, embed, summarise, persist, clean up."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time

from app.core.config import Settings
from app.core.errors import AppError, NotFoundError
from app.db.repositories import (
    ConversationRepository,
    MediaRepository,
    SegmentRepository,
    ThumbnailRepository,
)
from app.models.domain import Media, MediaStatus, Segment, SegmentKind, new_id, utcnow
from app.services.llm import prompts
from app.services.llm.base import CallStats, call_stats, wait_listener
from app.services.llm.factory import Providers
from app.services.media.extractors import Extractor
from app.services.media.staging import Staging

log = logging.getLogger(__name__)

_SUMMARY_CHARS = 400


def pipeline_signature(settings: Settings) -> str:
    """Derived data is reused only if the same models and sampling produced it."""
    parts = {
        "provider": settings.llm_provider,
        "models": settings.models,
        "dims": settings.embedding_dimensions,
        "sampling": [
            settings.video_frame_interval_seconds,
            settings.video_scene_threshold,
            settings.video_max_frames,
            settings.video_change_ratio,
        ],
        "thumbnails": settings.store_thumbnails,
        "prompt": prompts.INGEST_PROMPT_VERSION,
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


class MediaProcessor:
    def __init__(
        self,
        settings: Settings,
        providers: Providers,
        media: MediaRepository,
        segments: SegmentRepository,
        thumbnails: ThumbnailRepository,
        conversations: ConversationRepository,
        staging: Staging,
    ) -> None:
        self.settings, self.providers, self.staging = settings, providers, staging
        self.media, self.segments, self.thumbnails = media, segments, thumbnails
        self.conversations = conversations
        self.extractor = Extractor(settings, providers)

    async def process(self, media_id: str) -> None:
        try:
            media = await self.media.get(media_id)
        except NotFoundError:
            self.staging.remove(media_id)  # deleted while queued
            return
        if media.status == MediaStatus.READY:
            self.staging.remove(media_id)
            return

        started = time.perf_counter()
        stats = CallStats()
        token = call_stats.set(stats)

        async def explain_wait(seconds: int) -> None:
            await self.media.update(media_id, stage=f"Waiting {seconds} s for Gemini's rate limit")

        listening = wait_listener.set(explain_wait)
        try:
            queued_ms = int((utcnow() - media.created_at).total_seconds() * 1000)
            await self.media.update(
                media_id, status=MediaStatus.PROCESSING, stage="Starting", progress=0.05, error=None
            )
            async with asyncio.timeout(self.settings.job_timeout_seconds):
                if not await self._reuse(media):
                    await self._build(media)
            current = await self.media.get(media_id)
            timings = current.timings_ms | {
                "queued": queued_ms,
                "processing": int((time.perf_counter() - started) * 1000),
            }
            await self.media.update(
                media_id,
                status=MediaStatus.READY,
                stage="Ready",
                progress=1.0,
                timings_ms=timings,
                model_calls=stats.calls,
            )
            log.info(
                "media processed",
                extra={"media_id": media_id, "model_calls": stats.calls, "timings_ms": timings},
            )
        except NotFoundError:
            # The file was removed while it was being processed: leave nothing behind.
            await self._discard(media_id)
        except asyncio.CancelledError:
            await self.media.update(media_id, status=MediaStatus.QUEUED, stage="Waiting to resume")
            raise
        except Exception as exc:
            # TaskGroup wraps failures; report the underlying application error.
            if not await self.media.exists(media_id):
                await self._discard(media_id)
                return
            cause: BaseException = exc
            while isinstance(cause, BaseExceptionGroup):
                cause = cause.exceptions[0]
            expected = isinstance(cause, (AppError, TimeoutError))
            if isinstance(cause, TimeoutError):
                message = "Processing took too long. Try a shorter file."
            elif isinstance(cause, AppError):
                message = cause.message
            else:
                message = "Processing failed unexpectedly."
            log.warning(
                "media processing failed",
                extra={"media_id": media_id, "error_type": type(cause).__name__},
                exc_info=None if expected else cause,
            )
            await self.media.update(
                media_id, status=MediaStatus.FAILED, stage="Failed", error=message, progress=1.0
            )
        finally:
            call_stats.reset(token)
            wait_listener.reset(listening)
            current_task = asyncio.current_task()
            if not (current_task and current_task.cancelling()):
                self.staging.remove(media_id)
            await self.conversations.bump_media_version(media.conversation_id)

    async def _discard(self, media_id: str) -> None:
        await self.segments.delete_for_media(media_id)
        await self.thumbnails.delete_for_media(media_id)

    async def _progress(self, media_id: str, stage: str, fraction: float) -> None:
        await self.media.update(media_id, stage=stage, progress=fraction)

    async def _reuse(self, media: Media) -> bool:
        """Same bytes, same pipeline: copy derived data and make no model calls."""
        source = await self.media.find_reusable(
            media.sha256, pipeline_signature(self.settings), media.id
        )
        if not source:
            return False
        copies: list[Segment] = []
        thumbs: dict[str, str | None] = {}

        async def copy_thumb(thumb_id: str | None) -> str | None:
            if thumb_id is None:
                return None
            if thumb_id not in thumbs:
                data = await self.thumbnails.find(thumb_id)
                thumbs[thumb_id] = (
                    await self.thumbnails.add(media.conversation_id, media.id, data)
                    if data
                    else None
                )
            return thumbs[thumb_id]

        for segment in await self.segments.for_media(source.id):
            copies.append(
                segment.model_copy(
                    update={
                        "id": new_id("seg"),
                        "conversation_id": media.conversation_id,
                        "media_id": media.id,
                        "thumbnail_id": await copy_thumb(segment.thumbnail_id),
                    }
                )
            )
        if not copies:
            return False
        await self.segments.replace_for_media(media.id, copies)
        await self.media.update(
            media.id,
            kind=source.kind,
            duration=source.duration,
            width=source.width,
            height=source.height,
            has_audio=source.has_audio,
            summary=source.summary,
            warnings=source.warnings,
            thumbnail_id=await copy_thumb(source.thumbnail_id),
            segment_count=len(copies),
            pipeline_signature=pipeline_signature(self.settings),
            reused=True,
        )
        return True

    async def _build(self, media: Media) -> None:
        path = self.staging.find(media.id)
        if path is None:
            raise AppError("The upload expired before processing. Please add the file again.")

        await self.thumbnails.delete_for_media(media.id)  # safe to re-run a job

        async def save_thumbnail(jpeg: bytes) -> str | None:
            if not self.settings.store_thumbnails:
                return None
            return await self.thumbnails.add(media.conversation_id, media.id, jpeg)

        result = await self.extractor.extract(
            media,
            path,
            save_thumbnail,
            lambda stage, fraction: self._progress(media.id, stage, fraction),
        )
        if not result.segments:
            raise AppError("Nothing searchable could be extracted from this file.")

        await self._progress(media.id, "Indexing", 0.85)
        embed_started = time.perf_counter()
        # The filename and position give each vector a little context of its own.
        texts = [self._embedding_text(media, s) for s in result.segments]
        vectors = await self.providers.embedder.embed(texts, "document")
        for segment, vector in zip(result.segments, vectors, strict=True):
            segment.embedding = vector
        result.timings_ms["embedding"] = int((time.perf_counter() - embed_started) * 1000)
        await self.segments.replace_for_media(media.id, result.segments)

        await self.media.update(
            media.id,
            kind=result.kind,
            duration=result.duration,
            width=result.width,
            height=result.height,
            has_audio=result.has_audio,
            summary=self._summarise(result.segments),
            warnings=result.warnings,
            thumbnail_id=result.thumbnail_id,
            segment_count=len(result.segments),
            timings_ms=result.timings_ms,
            pipeline_signature=pipeline_signature(self.settings),
        )

    @staticmethod
    def _embedding_text(media: Media, segment: Segment) -> str:
        spoken = segment.kind in (SegmentKind.AUDIO_SPEECH, SegmentKind.VIDEO_SPEECH)
        return f"{media.filename} | {'spoken' if spoken else 'seen'}: {segment.text}"

    @staticmethod
    def _summarise(segments: list[Segment]) -> str:
        """What the planner needs to tell files apart, taken evenly from the whole file."""
        step = max(1, len(segments) // 4)
        share = _SUMMARY_CHARS // min(4, len(segments))
        return " ".join(s.text[:share] for s in segments[::step][:4])[:_SUMMARY_CHARS]
