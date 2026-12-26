from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.core.errors import PayloadTooLargeError, UnsupportedMediaError
from app.services.llm.base import TranscriptPiece
from app.services.llm.speech import Word, words_to_pieces
from app.services.media.sampling import select_distinct
from app.services.media.speech import chunk_pieces
from app.services.media.staging import Staging
from app.services.media.validation import FORMATS, format_for, sanitize_filename, sniff


@pytest.mark.parametrize(
    ("header", "family"),
    [
        (b"\xff\xd8\xff\xe0", "jpeg"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
        (b"\x00\x00\x00\x20ftypisom", "isobmff"),
        (b"\x1a\x45\xdf\xa3", "matroska"),
        (b"ID3\x04", "mp3"),
        (b"\xff\xf1\x50", "aac"),
        (b"<html>", None),
    ],
)
def test_sniff(header: bytes, family: str | None) -> None:
    assert sniff(header) == family


def test_every_required_format_is_supported() -> None:
    assert {"jpg", "jpeg", "png", "webp", "mp4", "mov", "webm", "mp3", "wav", "m4a", "aac"} <= set(
        FORMATS
    )
    with pytest.raises(UnsupportedMediaError):
        format_for("setup.exe")


@pytest.mark.parametrize(
    ("given", "safe"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\a\\clip.mp4", "clip.mp4"),
        ("a\x00b<c>.png", "a_b_c_.png"),
        ("...", "unnamed"),
    ],
)
def test_filenames_cannot_escape(given: str, safe: str) -> None:
    assert sanitize_filename(given) == safe


class _Bytes:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, size: int = -1) -> bytes:
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


async def test_oversized_uploads_leave_nothing_behind(tmp_path: Path) -> None:
    staging = Staging(tmp_path, max_bytes=10, ttl_seconds=60)
    _, fmt = format_for("a.jpg")
    with pytest.raises(PayloadTooLargeError):
        await staging.save(
            _Bytes(b"\xff\xd8\xff" + b"0" * 100), "a.jpg", fmt, staging.path_for("m", "jpg")
        )
    assert list(tmp_path.iterdir()) == []


def test_sweep_removes_only_expired_files(tmp_path: Path) -> None:
    staging = Staging(tmp_path, max_bytes=10, ttl_seconds=-1)
    (tmp_path / "old.bin").write_bytes(b"x")
    assert staging.sweep() == 1


def _frame(path: Path, box: int | None) -> Path:
    image = Image.new("RGB", (320, 180), (200, 200, 200))
    if box is not None:
        ImageDraw.Draw(image).rectangle([box, 60, box + 40, 150], fill=(20, 60, 200))
    image.save(path)
    return path


def test_static_frames_collapse_but_small_changes_are_kept(tmp_path: Path) -> None:
    positions = [None, None, None, 30, 30, 200, 200]
    frames = [(float(i), _frame(tmp_path / f"{i}.jpg", p)) for i, p in enumerate(positions)]
    kept = select_distinct(frames, change_ratio=0.015, max_frames=10)
    assert [f.time for f in kept] == [0.0, 3.0, 5.0]
    assert [f.time for f in select_distinct(frames, change_ratio=0.015, max_frames=2)][0] == 0.0


def test_words_split_on_sentences_pauses_and_speakers() -> None:
    words = [
        Word(0.0, 0.4, "Hello", "a"), Word(0.4, 0.9, "team.", "a"),
        Word(1.0, 1.4, "Next", "a"), Word(4.0, 4.4, "later", "a"),
        Word(4.5, 4.9, "Yes", "b"),
    ]  # fmt: skip
    pieces = words_to_pieces(words)
    assert [p.text for p in pieces] == ["Hello team.", "Next", "later", "Yes"]
    assert (pieces[0].start, pieces[0].end) == (0.0, 0.9)


def test_a_word_does_not_absorb_the_silence_after_it() -> None:
    pieces = words_to_pieces([Word(13.0, 13.4, "Friday."), Word(16.0, 20.0, "Next.")])
    assert [(p.start, p.end) for p in pieces] == [(13.0, 13.4), (16.0, 17.2)]


def test_chunks_stay_short_enough_to_cite() -> None:
    pieces = [TranscriptPiece(i * 4.0, i * 4.0 + 3.5, f"sentence {i}") for i in range(10)]
    chunks = chunk_pieces(pieces)
    assert all(c.end - c.start <= 15 for c in chunks)
    assert " ".join(c.text for c in chunks) == " ".join(p.text for p in pieces)
    assert chunks[0].start == 0.0 and chunks[-1].end == 39.5
