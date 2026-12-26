"""Accepts uploads: validate, stage, deduplicate, hand off for processing."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.core.config import Settings
from app.core.errors import AppError, ConflictError, ValidationError
from app.db.repositories import ConversationRepository, MediaRepository
from app.models.domain import Media, MediaStatus, new_id
from app.services.media.staging import AsyncReadable, Staging
from app.services.media.validation import format_for, sanitize_filename

log = logging.getLogger(__name__)

Dispatch = Callable[[str], Awaitable[None]]


@dataclass
class Upload:
    filename: str
    stream: AsyncReadable


@dataclass
class IngestResult:
    filename: str
    media: Media | None = None
    duplicate: bool = False
    error_code: str | None = None
    error: str | None = None


class IngestionService:
    def __init__(
        self,
        settings: Settings,
        conversations: ConversationRepository,
        media: MediaRepository,
        staging: Staging,
        dispatch: Dispatch,
    ) -> None:
        self.settings, self.staging, self.dispatch = settings, staging, dispatch
        self.conversations, self.media = conversations, media

    async def ingest(self, conversation_id: str, uploads: Sequence[Upload]) -> list[IngestResult]:
        await self.conversations.get(conversation_id)
        if not uploads:
            raise ValidationError("No files were provided.")
        if len(uploads) > self.settings.max_files_per_upload:
            raise ValidationError(
                f"Upload at most {self.settings.max_files_per_upload} files at a time."
            )
        results = []
        for upload in uploads:  # one bad file never rejects the rest
            name = sanitize_filename(upload.filename)
            try:
                results.append(await self._one(conversation_id, name, upload.stream))
            except AppError as exc:
                results.append(IngestResult(name, error_code=exc.code, error=exc.message))
        return results

    async def _one(
        self, conversation_id: str, filename: str, stream: AsyncReadable
    ) -> IngestResult:
        started = time.perf_counter()
        ext, fmt = format_for(filename)
        media_id = new_id("med")
        staged = await self.staging.save(
            stream, filename, fmt, self.staging.path_for(media_id, ext)
        )
        try:
            existing = await self.media.find_by_hash(conversation_id, staged.sha256)
            if existing:
                if existing.status != MediaStatus.FAILED:
                    self.staging.remove(media_id)
                    return IngestResult(filename, media=existing, duplicate=True)
                # Retrying a failed file: reuse its record.
                staged.path.rename(self.staging.path_for(existing.id, ext))
                await self.media.update(
                    existing.id,
                    status=MediaStatus.QUEUED,
                    stage="Waiting to be processed",
                    progress=0.0,
                    error=None,
                )
                await self.dispatch(existing.id)
                return IngestResult(filename, media=await self.media.get(existing.id))
            media = Media(
                id=media_id,
                conversation_id=conversation_id,
                filename=filename,
                kind=fmt.kind,
                mime_type=fmt.mime_type,
                size_bytes=staged.size_bytes,
                sha256=staged.sha256,
                timings_ms={"upload": int((time.perf_counter() - started) * 1000)},
            )
            try:
                await self.media.create(media)
            except ConflictError:
                # Another request added the same bytes between the check and the insert.
                self.staging.remove(media_id)
                other = await self.media.find_by_hash(conversation_id, staged.sha256)
                return IngestResult(filename, media=other, duplicate=True)
            await self.conversations.bump_media_version(conversation_id)
            await self.dispatch(media.id)
            return IngestResult(filename, media=media)
        except BaseException:
            self.staging.remove(media_id)
            raise
