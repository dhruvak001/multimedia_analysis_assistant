"""The only ways the agent can read data. Inputs are bounded; failures are reported, not raised."""

from __future__ import annotations

import logging

from pydantic import BaseModel, Field

from app.agent.state import CatalogEntry, EvidenceItem
from app.core.errors import ProviderError
from app.db.repositories import SegmentRepository
from app.models.domain import Segment, SegmentKind
from app.services.llm.contracts import ToolCall
from app.services.media.extractors import clock
from app.services.retrieval.retriever import Hit, RetrievalIndex

log = logging.getLogger(__name__)

MAX_RESULTS = 20
MAX_WINDOW_ITEMS = 16
DEFAULT_WINDOW_SECONDS = 30.0

_KINDS: dict[str, set[SegmentKind] | None] = {
    "search_media": None,
    "search_images": {SegmentKind.IMAGE},
    "search_video_frames": {SegmentKind.VIDEO_FRAME},
    "search_audio_transcripts": {SegmentKind.AUDIO_SPEECH, SegmentKind.VIDEO_SPEECH},
}

_LABELS = {
    SegmentKind.IMAGE: ("image", "image"),
    SegmentKind.VIDEO_FRAME: ("video", "video frame"),
    SegmentKind.VIDEO_SPEECH: ("video", "speech in video"),
    SegmentKind.AUDIO_SPEECH: ("audio", "speech in audio"),
}


class ToolContext(BaseModel):
    conversation_id: str
    media_version: int
    catalog: list[CatalogEntry]
    question: str
    scope: list[str] = Field(default_factory=list, description="Media ids the user restricted to.")
    top_k: int = 10

    def resolve(self, aliases: list[str]) -> list[str]:
        """Aliases to media ids, never escaping the user's selection."""
        ids = [e.media_id for e in self.catalog if e.alias in aliases]
        if self.scope:
            ids = [i for i in ids if i in self.scope] or list(self.scope)
        return ids


class ToolResult(BaseModel):
    tool: str
    items: list[EvidenceItem] = Field(default_factory=list)
    error: str | None = None


def evidence_from_segment(
    segment: Segment, entry: CatalogEntry, score: float = 0.0
) -> EvidenceItem:
    media_type, label = _LABELS[segment.kind]
    if segment.start is not None:
        label += f" {clock(segment.start)}-{clock(segment.end or segment.start)}"
    if segment.speaker:
        label += f" ({segment.speaker})"
    return EvidenceItem(
        segment_id=segment.id,
        media_id=segment.media_id,
        filename=entry.filename,
        sha256=entry.sha256,
        type=media_type,  # type: ignore[arg-type]
        label=label,
        start=segment.start,
        end=segment.end,
        text=segment.text,
        thumbnail_id=segment.thumbnail_id or entry.thumbnail_id,
        speaker=segment.speaker,
        score=score,
    )


class MediaTools:
    def __init__(self, index: RetrievalIndex, segments: SegmentRepository) -> None:
        self.index, self.segments = index, segments

    async def run(self, call: ToolCall, context: ToolContext) -> ToolResult:
        try:
            if call.tool in _KINDS:
                items = await self._search(call, context)
            elif call.tool in ("get_video_context", "get_audio_segments"):
                items = await self._window(call, context)
            elif call.tool == "get_media_overview":
                items = await self._overview(call, context)
            else:
                items = self._metadata(call, context)
        except ProviderError:
            raise
        except Exception as exc:
            log.exception("tool failed", extra={"tool": call.tool})
            return ToolResult(tool=call.tool, error=type(exc).__name__)
        return ToolResult(tool=call.tool, items=items)

    def _wrap(self, hits: list[Hit], context: ToolContext) -> list[EvidenceItem]:
        entries = {e.media_id: e for e in context.catalog}
        return [
            evidence_from_segment(h.segment, entries[h.segment.media_id], h.score)
            for h in hits
            if h.segment.media_id in entries
        ]

    async def _search(self, call: ToolCall, context: ToolContext) -> list[EvidenceItem]:
        hits = await self.index.search(
            context.conversation_id,
            context.media_version,
            (call.query or context.question)[:500],
            media_ids=context.resolve(call.media) or context.scope or None,
            kinds=_KINDS[call.tool],
            limit=min(context.top_k, MAX_RESULTS),
        )
        return self._wrap(hits, context)

    async def _overview(self, call: ToolCall, context: ToolContext) -> list[EvidenceItem]:
        hits = await self.index.overview(
            context.conversation_id,
            context.media_version,
            context.resolve(call.media) or context.scope,
            MAX_RESULTS + 4,
        )
        return self._wrap(hits, context)

    async def _window(self, call: ToolCall, context: ToolContext) -> list[EvidenceItem]:
        media_ids = context.resolve(call.media) or context.scope
        start = max(0.0, call.start or 0.0)
        end = call.end if call.end is not None else start + DEFAULT_WINDOW_SECONDS
        entries = {e.media_id: e for e in context.catalog}
        items: list[EvidenceItem] = []
        for media_id in media_ids[:3]:
            if media_id not in entries:
                continue
            found = await self.segments.for_media(media_id, start, max(end, start))
            items += [
                evidence_from_segment(s, entries[media_id], 1.0) for s in found[:MAX_WINDOW_ITEMS]
            ]
        return items

    def _metadata(self, call: ToolCall, context: ToolContext) -> list[EvidenceItem]:
        wanted = set(context.resolve(call.media) or context.scope)
        items = []
        for entry in context.catalog:
            if wanted and entry.media_id not in wanted:
                continue
            length = f", length {clock(entry.duration)}" if entry.duration else ""
            items.append(
                EvidenceItem(
                    segment_id=f"file:{entry.media_id}",
                    media_id=entry.media_id,
                    filename=entry.filename,
                    sha256=entry.sha256,
                    type="file",
                    label="file details",
                    text=(
                        f"{entry.kind} file named {entry.filename}{length}, status {entry.status}."
                    ),
                    thumbnail_id=entry.thumbnail_id,
                    score=1.0,
                )
            )
        return items
