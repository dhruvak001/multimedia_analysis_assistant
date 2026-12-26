"""Upload validation. A file must pass the extension, the magic bytes and (later) the decoder."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.core.errors import UnsupportedMediaError
from app.models.domain import MediaKind


@dataclass(frozen=True)
class MediaFormat:
    kind: MediaKind
    mime_type: str
    signatures: tuple[str, ...]


# To support another format, add a row here (and a signature below if it is new).
FORMATS: dict[str, MediaFormat] = {
    "jpg": MediaFormat(MediaKind.IMAGE, "image/jpeg", ("jpeg",)),
    "jpeg": MediaFormat(MediaKind.IMAGE, "image/jpeg", ("jpeg",)),
    "png": MediaFormat(MediaKind.IMAGE, "image/png", ("png",)),
    "webp": MediaFormat(MediaKind.IMAGE, "image/webp", ("webp",)),
    "mp4": MediaFormat(MediaKind.VIDEO, "video/mp4", ("isobmff",)),
    "m4v": MediaFormat(MediaKind.VIDEO, "video/mp4", ("isobmff",)),
    "mov": MediaFormat(MediaKind.VIDEO, "video/quicktime", ("isobmff",)),
    "webm": MediaFormat(MediaKind.VIDEO, "video/webm", ("matroska",)),
    "mkv": MediaFormat(MediaKind.VIDEO, "video/x-matroska", ("matroska",)),
    "mp3": MediaFormat(MediaKind.AUDIO, "audio/mpeg", ("mp3",)),
    "wav": MediaFormat(MediaKind.AUDIO, "audio/wav", ("wav",)),
    "m4a": MediaFormat(MediaKind.AUDIO, "audio/mp4", ("isobmff",)),
    "aac": MediaFormat(MediaKind.AUDIO, "audio/aac", ("aac", "mp3")),
    "ogg": MediaFormat(MediaKind.AUDIO, "audio/ogg", ("ogg",)),
    "flac": MediaFormat(MediaKind.AUDIO, "audio/flac", ("flac",)),
}


def sniff(header: bytes) -> str | None:
    if header.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav"
    if header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "isobmff"
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if header.startswith(b"OggS"):
        return "ogg"
    if header.startswith(b"fLaC"):
        return "flac"
    if header.startswith(b"ID3"):
        return "mp3"
    if len(header) >= 2 and header[0] == 0xFF:
        if header[1] & 0xF6 == 0xF0:
            return "aac"
        if header[1] & 0xE0 == 0xE0:
            return "mp3"
    return None


_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')


def sanitize_filename(name: str) -> str:
    """Display name only. Files on disk are always named by generated ids."""
    base = unicodedata.normalize("NFC", name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _UNSAFE.sub("_", base).strip(" .")
    if not base:
        return "unnamed"
    if len(base) > 160:
        stem, dot, ext = base.rpartition(".")
        base = f"{stem[:150]}{dot}{ext}" if dot and len(ext) <= 8 else base[:160]
    return base


def format_for(filename: str) -> tuple[str, MediaFormat]:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in FORMATS:
        supported = ", ".join(sorted(FORMATS))
        raise UnsupportedMediaError(
            f"'{filename}' is not a supported format. Supported: {supported}."
        )
    return ext, FORMATS[ext]


def check_signature(filename: str, fmt: MediaFormat, header: bytes) -> None:
    if sniff(header) not in fmt.signatures:
        raise UnsupportedMediaError(
            f"The contents of '{filename}' do not match its extension. "
            "The file may be corrupted or renamed."
        )
