"""Audio track to timestamped, searchable chunks."""

from __future__ import annotations

from pathlib import Path

from app.services.llm.base import Transcriber, TranscriptPiece
from app.services.media import ffmpeg

_PART_SECONDS = 1200
_SILENCE_DB = -50.0
_CHUNK_SECONDS = 15.0
_CHUNK_CHARS = 240
_CHUNK_GAP = 1.5


async def transcribe_track(
    source: Path,
    work_dir: Path,
    duration: float,
    transcriber: Transcriber,
    timeout: float,
) -> tuple[list[TranscriptPiece], list[str]]:
    """Returns (pieces, warnings). Silent tracks are skipped: models hallucinate on silence."""
    audio = work_dir / "audio.mp3"
    await ffmpeg.extract_audio(source, audio, timeout)
    if await ffmpeg.peak_volume_db(audio, timeout) < _SILENCE_DB:
        return [], ["The audio track is silent, so there is no transcript."]

    pieces: list[TranscriptPiece] = []
    offset = 0.0
    while offset < duration:
        length = min(_PART_SECONDS, duration - offset)
        if duration <= _PART_SECONDS:
            part = audio
        else:
            part = work_dir / f"audio_{int(offset):06d}.mp3"
            await ffmpeg.cut_audio(audio, part, offset, length, timeout)
        for piece in await transcriber.transcribe(part, length):
            start = min(offset + piece.start, duration)
            end = min(offset + piece.end, duration)
            pieces.append(TranscriptPiece(start, max(end, start), piece.text, piece.speaker))
        offset += _PART_SECONDS
    warnings = [] if pieces else ["No speech was recognised in the audio."]
    return pieces, warnings


def chunk_pieces(pieces: list[TranscriptPiece]) -> list[TranscriptPiece]:
    """Merge short neighbours into chunks small enough to cite a precise moment."""
    chunks: list[TranscriptPiece] = []
    for piece in sorted(pieces, key=lambda p: p.start):
        last = chunks[-1] if chunks else None
        if (
            last
            and last.speaker == piece.speaker
            and piece.start - last.end <= _CHUNK_GAP
            and piece.end - last.start <= _CHUNK_SECONDS
            and len(last.text) + len(piece.text) < _CHUNK_CHARS
        ):
            chunks[-1] = TranscriptPiece(
                last.start, piece.end, f"{last.text} {piece.text}", last.speaker
            )
        else:
            chunks.append(piece)
    return chunks
