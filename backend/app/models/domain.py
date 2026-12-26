"""Domain objects as they are persisted and returned by the service layer."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from time import time_ns
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


def new_id(prefix: str) -> str:
    """Sorts by creation time, which breaks ties between records made in one millisecond."""
    return f"{prefix}_{time_ns():016x}{uuid4().hex[:8]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


class MediaKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"


class MediaStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class SegmentKind(StrEnum):
    IMAGE = "image"
    VIDEO_FRAME = "video_frame"
    VIDEO_SPEECH = "video_transcript"
    AUDIO_SPEECH = "audio_transcript"


class Media(BaseModel):
    id: str = Field(default_factory=lambda: new_id("med"))
    conversation_id: str
    filename: str
    kind: MediaKind
    mime_type: str
    size_bytes: int
    sha256: str
    status: MediaStatus = MediaStatus.QUEUED
    stage: str = "Waiting to be processed"
    progress: float = 0.0
    error: str | None = None
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool | None = None
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    thumbnail_id: str | None = None
    segment_count: int = 0
    timings_ms: dict[str, int] = Field(default_factory=dict)
    model_calls: int = 0
    reused: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Segment(BaseModel):
    """One retrievable piece of evidence derived from a media file."""

    id: str = Field(default_factory=lambda: new_id("seg"))
    conversation_id: str
    media_id: str
    kind: SegmentKind
    start: float | None = None
    end: float | None = None
    text: str
    speaker: str | None = None
    thumbnail_id: str | None = None
    embedding: list[float] = Field(default_factory=list, exclude=True, repr=False)


class Citation(BaseModel):
    ref: int
    evidence_id: str
    type: Literal["image", "video", "audio", "file"]
    media_id: str
    filename: str
    sha256: str
    start: float | None = None
    end: float | None = None
    thumbnail_id: str | None = None
    snippet: str
    speaker: str | None = None


class AnswerBlock(BaseModel):
    text: str
    refs: list[int] = Field(default_factory=list)


MessageStatus = Literal[
    "answered",
    "partial",
    "abstained",
    "clarification",
    "approval_required",
    "action_completed",
    "action_cancelled",
    "info",
]


class Message(BaseModel):
    id: str = Field(default_factory=lambda: new_id("msg"))
    conversation_id: str
    seq: int = 0
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime = Field(default_factory=utcnow)
    status: MessageStatus | None = None
    blocks: list[AnswerBlock] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    clarification_options: list[str] = Field(default_factory=list)
    approval_id: str | None = None
    media_ids: list[str] = Field(default_factory=list)
    timings_ms: dict[str, int] = Field(default_factory=dict)
    model_calls: int = 0
    cached: bool = False
    steps: list[str] = Field(default_factory=list)


class Conversation(BaseModel):
    id: str = Field(default_factory=lambda: new_id("con"))
    title: str = "New conversation"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    media_version: int = 0
    message_seq: int = 0


ActionName = Literal["delete_conversation", "delete_media", "export_conversation"]


class Approval(BaseModel):
    id: str
    conversation_id: str
    action: ActionName
    params: dict[str, Any] = Field(default_factory=dict)
    summary: str
    source: Literal["chat", "web", "mcp"] = "chat"
    status: Literal["pending", "approved", "rejected", "executed", "failed"] = "pending"
    result: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
