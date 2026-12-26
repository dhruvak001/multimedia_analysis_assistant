"""Hybrid retrieval over one conversation's evidence.

`RetrievalIndex` is the seam for a dedicated vector database: the default
implementation ranks in memory with numpy, which suits thousands of segments.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from app.core.config import Settings
from app.db.repositories import SegmentRepository
from app.models.domain import Segment, SegmentKind
from app.services.cache import Cache
from app.services.llm.base import Embedder

_RRF_K = 60
_DUPLICATE_SIMILARITY = 0.985
_CACHED_CONVERSATIONS = 16


@dataclass(frozen=True)
class Hit:
    segment: Segment
    score: float
    similarity: float


class RetrievalIndex(Protocol):
    async def search(
        self,
        conversation_id: str,
        version: int,
        query: str,
        *,
        media_ids: list[str] | None = None,
        kinds: set[SegmentKind] | None = None,
        limit: int = 10,
    ) -> list[Hit]: ...

    async def overview(
        self, conversation_id: str, version: int, media_ids: list[str], limit: int
    ) -> list[Hit]: ...


@dataclass
class _Corpus:
    segments: list[Segment]
    matrix: np.ndarray  # one L2-normalised row per segment


def fuse(rankings: list[list[str]], k: int = _RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion: combines rankings whose raw scores are not comparable."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


class HybridIndex:
    def __init__(
        self,
        settings: Settings,
        segments: SegmentRepository,
        embedder: Embedder,
        cache: Cache,
    ) -> None:
        self.settings, self.segments, self.embedder, self.cache = (
            settings,
            segments,
            embedder,
            cache,
        )
        self._corpora: OrderedDict[tuple[str, int], _Corpus] = OrderedDict()

    async def _corpus(self, conversation_id: str, version: int) -> _Corpus:
        key = (conversation_id, version)
        if key not in self._corpora:
            segments = await self.segments.for_conversation(conversation_id)
            segments = [s for s in segments if s.embedding]
            width = max((len(s.embedding) for s in segments), default=1)
            # Vectors from a different embedding model cannot be compared: zero them.
            matrix = np.array(
                [s.embedding if len(s.embedding) == width else [0.0] * width for s in segments],
                dtype=np.float32,
            ).reshape(len(segments), width)
            matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)
            self._corpora[key] = _Corpus(segments, matrix)
            while len(self._corpora) > _CACHED_CONVERSATIONS:
                self._corpora.popitem(last=False)
        self._corpora.move_to_end(key)
        return self._corpora[key]

    async def _query_vector(self, query: str) -> np.ndarray:
        digest = hashlib.sha256(f"{self.embedder.name}|{query}".encode()).hexdigest()
        cached = await self.cache.get_json(f"emb:{digest}")
        if cached is None:
            [cached] = await self.embedder.embed([query], "query")
            await self.cache.set_json(f"emb:{digest}", cached, ttl=86400)
        vector = np.array(cached, dtype=np.float32)
        return vector / max(float(np.linalg.norm(vector)), 1e-9)

    async def search(
        self,
        conversation_id: str,
        version: int,
        query: str,
        *,
        media_ids: list[str] | None = None,
        kinds: set[SegmentKind] | None = None,
        limit: int = 10,
    ) -> list[Hit]:
        corpus = await self._corpus(conversation_id, version)
        allowed = [
            i
            for i, s in enumerate(corpus.segments)
            if (not media_ids or s.media_id in media_ids) and (not kinds or s.kind in kinds)
        ]
        if not allowed:
            return []
        vector, keyword_ids = await asyncio.gather(
            self._query_vector(query),
            self.segments.text_search(conversation_id, query, limit * 4),
        )
        if vector.shape[0] != corpus.matrix.shape[1]:
            similarities = np.zeros(len(allowed), dtype=np.float32)
        else:
            similarities = corpus.matrix[allowed] @ vector
        similarity = {
            corpus.segments[i].id: float(s) for i, s in zip(allowed, similarities, strict=True)
        }
        by_id = {corpus.segments[i].id: i for i in allowed}
        semantic = sorted(similarity, key=similarity.__getitem__, reverse=True)[: limit * 4]
        keywords = [i for i in keyword_ids if i in by_id]
        fused = fuse([semantic, keywords])

        best = max(similarity.values(), default=0.0)
        floor = max(
            self.settings.retrieval_min_similarity,
            best - self.settings.retrieval_relative_margin,
        )
        relevant = [
            i for i in sorted(fused, key=fused.__getitem__, reverse=True)
            if similarity[i] >= floor or i in keywords
        ]  # fmt: skip

        chosen: list[Hit] = []
        per_media: dict[str, int] = {}
        media_count = len({corpus.segments[i].media_id for i in allowed})
        cap = max(3, (2 * limit) // max(media_count, 1))  # no single file crowds out the rest
        for segment_id in relevant:
            index = by_id[segment_id]
            segment = corpus.segments[index]
            if per_media.get(segment.media_id, 0) >= cap:
                continue
            if self._duplicates(corpus, index, chosen, by_id):
                continue
            chosen.append(Hit(segment, fused[segment_id], similarity[segment_id]))
            per_media[segment.media_id] = per_media.get(segment.media_id, 0) + 1
            if len(chosen) >= limit:
                break
        return chosen

    @staticmethod
    def _duplicates(corpus: _Corpus, index: int, chosen: list[Hit], by_id: dict[str, int]) -> bool:
        segment = corpus.segments[index]
        for hit in chosen:
            other = hit.segment
            if other.media_id != segment.media_id or other.kind != segment.kind:
                continue
            if segment.kind != SegmentKind.VIDEO_FRAME:
                continue  # repeated speech at another time is a separate piece of evidence
            if float(corpus.matrix[index] @ corpus.matrix[by_id[other.id]]) > _DUPLICATE_SIMILARITY:
                # Keep the earlier moment: "when does X first happen" depends on it.
                if (segment.start or 0) < (other.start or 0):
                    chosen[chosen.index(hit)] = Hit(segment, hit.score, hit.similarity)
                return True
        return False

    async def overview(
        self, conversation_id: str, version: int, media_ids: list[str], limit: int
    ) -> list[Hit]:
        """Even coverage across each file's timeline, for summaries and comparisons."""
        corpus = await self._corpus(conversation_id, version)
        by_media: dict[str, list[Segment]] = {}
        for segment in corpus.segments:
            if not media_ids or segment.media_id in media_ids:
                by_media.setdefault(segment.media_id, []).append(segment)
        if not by_media:
            return []
        budget = max(2, limit // len(by_media))
        hits: list[Hit] = []
        for segments in by_media.values():
            spoken = [s for s in segments if s.kind != SegmentKind.VIDEO_FRAME]
            frames = [s for s in segments if s.kind == SegmentKind.VIDEO_FRAME]
            share = budget // 2 if spoken and frames else budget
            picked = _spread(frames, share) + _spread(spoken, budget - min(share, len(frames)))
            hits.extend(Hit(s, 1.0, 1.0) for s in sorted(picked, key=lambda s: s.start or 0))
        return hits


def _spread(items: list[Segment], count: int) -> list[Segment]:
    if count <= 0 or not items:
        return []
    if len(items) <= count:
        return list(items)
    positions = np.linspace(0, len(items) - 1, count).round().astype(int)
    return [items[i] for i in sorted(set(positions.tolist()))]
