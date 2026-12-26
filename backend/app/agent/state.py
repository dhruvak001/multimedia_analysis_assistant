"""Typed graph state. Everything here is plain data so it can be checkpointed."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel


class CatalogEntry(BaseModel):
    alias: str
    media_id: str
    filename: str
    sha256: str
    kind: str
    status: str
    duration: float | None = None
    summary: str = ""
    thumbnail_id: str | None = None


class EvidenceItem(BaseModel):
    eid: str = ""
    segment_id: str
    media_id: str
    filename: str
    sha256: str
    type: Literal["image", "video", "audio", "file"]
    label: str
    start: float | None = None
    end: float | None = None
    text: str
    thumbnail_id: str | None = None
    speaker: str | None = None
    score: float = 0.0


def add_timings(left: dict[str, int], right: dict[str, int]) -> dict[str, int]:
    merged = dict(left or {})
    for key, value in (right or {}).items():
        merged[key] = merged.get(key, 0) + value
    return merged


class AgentState(TypedDict, total=False):
    run_id: str
    conversation_id: str
    question: str
    selected_media: list[str]
    requested_action: dict[str, Any] | None
    media_version: int
    history: list[str]
    catalog: list[dict[str, Any]]
    plan: dict[str, Any]
    cache_key: str
    cached: bool
    evidence: list[dict[str, Any]]
    retrieval_round: int
    found_more: bool
    generation_attempts: int
    feedback: str
    draft: dict[str, Any]
    checked: dict[str, Any]
    approval_id: str
    approved: bool
    result: dict[str, Any]
    steps: Annotated[list[str], operator.add]
    timings: Annotated[dict[str, int], add_timings]
