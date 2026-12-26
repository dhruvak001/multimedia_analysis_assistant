"""The only place original media touches disk, and only until it has been processed.

In Docker the staging directory is a tmpfs volume, so originals stay in memory.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.errors import PayloadTooLargeError, StorageFullError, ValidationError
from app.services.media.validation import MediaFormat, check_signature

log = logging.getLogger(__name__)

_CHUNK = 1024 * 1024


class AsyncReadable(Protocol):
    async def read(self, size: int = -1) -> bytes: ...


@dataclass(frozen=True)
class StagedFile:
    path: Path
    size_bytes: int
    sha256: str


class Staging:
    def __init__(self, root: Path, max_bytes: int, ttl_seconds: int) -> None:
        self.root, self.max_bytes, self.ttl_seconds = root, max_bytes, ttl_seconds
        root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def path_for(self, media_id: str, ext: str) -> Path:
        return self.root / f"{media_id}.{ext}"

    def find(self, media_id: str) -> Path | None:
        return next(iter(self.root.glob(f"{media_id}.*")), None)

    async def save(
        self, source: AsyncReadable, filename: str, fmt: MediaFormat, target: Path
    ) -> StagedFile:
        digest = hashlib.sha256()
        size = 0
        try:
            with target.open("xb") as out:
                while chunk := await source.read(_CHUNK):
                    if size == 0:
                        check_signature(filename, fmt, chunk[:32])
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise PayloadTooLargeError(
                            f"'{filename}' is larger than the {self.max_bytes // _CHUNK} MB limit."
                        )
                    digest.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise ValidationError(f"'{filename}' is empty.")
        except OSError as exc:
            target.unlink(missing_ok=True)
            if exc.errno != errno.ENOSPC:
                raise
            raise StorageFullError(
                "The upload area is full. Wait for files to finish processing, then retry."
            ) from exc
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return StagedFile(target, size, digest.hexdigest())

    def remove(self, media_id: str) -> None:
        for path in self.root.glob(f"{media_id}.*"):
            path.unlink(missing_ok=True)

    def sweep(self) -> int:
        """Delete anything left behind by a crash. Returns the number removed."""
        cutoff = time.time() - self.ttl_seconds
        removed = 0
        for path in self.root.iterdir():
            if path.stat().st_mtime >= cutoff:
                continue
            if path.is_dir():  # extracted audio and frames of a killed job
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed += 1
        if removed:
            log.info("removed expired staged files", extra={"count": removed})
        return removed
