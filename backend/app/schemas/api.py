"""Request and response bodies of the HTTP API."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core.config import Limits
from app.models.domain import Approval, Conversation, Media, Message, Segment


class CreateConversation(BaseModel):
    title: str | None = Field(default=None, max_length=Limits.TITLE_CHARS)


class RenameConversation(BaseModel):
    title: str = Field(min_length=1, max_length=Limits.TITLE_CHARS)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=Limits.QUESTION_CHARS)
    media_ids: list[str] = Field(default_factory=list, max_length=100)
    request_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class Decision(BaseModel):
    approved: bool


class ConversationList(BaseModel):
    conversations: list[Conversation]


class ConversationDetail(BaseModel):
    conversation: Conversation
    messages: list[Message]
    media: list[Media]
    approvals: list[Approval]


class UploadItem(BaseModel):
    filename: str
    media: Media | None = None
    duplicate: bool = False
    error_code: str | None = None
    error: str | None = None


class UploadResponse(BaseModel):
    results: list[UploadItem]


class MediaList(BaseModel):
    media: list[Media]


class ApprovalResponse(BaseModel):
    approval: Approval
    message: Message | None = None


class ApprovalList(BaseModel):
    approvals: list[Approval]


class EvidenceResponse(BaseModel):
    segment: Segment
    filename: str
    media_kind: str
    sha256: str
    context: list[Segment] = Field(description="Neighbouring segments of the same file.")


class HealthResponse(BaseModel):
    status: str
    checks: dict[str, bool]
    problems: list[str] = Field(default_factory=list)


class ConfigResponse(BaseModel):
    provider: str
    models: dict[str, str]
    mock: bool
    privacy_notice: str
    limits: dict[str, Any]
    formats: dict[str, list[str]]
    store_thumbnails: bool
