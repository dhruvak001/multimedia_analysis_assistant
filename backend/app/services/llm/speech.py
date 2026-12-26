"""Turns word-level timestamps into sentence-sized pieces."""

from __future__ import annotations

from dataclasses import dataclass

from app.services.llm.base import TranscriptPiece

_SENTENCE_END = (".", "?", "!", "。", "？", "！")
_PAUSE_SECONDS = 0.8
_MAX_SECONDS = 12.0
# Providers stretch a word's end into the silence after it; no word lasts this long.
_MAX_WORD_SECONDS = 1.2


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    speaker: str | None = None


def words_to_pieces(words: list[Word]) -> list[TranscriptPiece]:
    """Break on sentence ends, long pauses, speaker changes and a hard length cap."""
    pieces: list[TranscriptPiece] = []
    current: list[Word] = []

    def flush() -> None:
        if current:
            pieces.append(
                TranscriptPiece(
                    start=current[0].start,
                    end=current[-1].end,
                    text=" ".join(w.text for w in current),
                    speaker=current[0].speaker,
                )
            )
            current.clear()

    for raw in words:
        end = min(raw.end, raw.start + _MAX_WORD_SECONDS)
        word = Word(raw.start, end, raw.text, raw.speaker)
        if current and (
            word.speaker != current[-1].speaker
            or word.start - current[-1].end > _PAUSE_SECONDS
            or word.end - current[0].start > _MAX_SECONDS
        ):
            flush()
        current.append(word)
        if word.text.endswith(_SENTENCE_END):
            flush()
    flush()
    return pieces
