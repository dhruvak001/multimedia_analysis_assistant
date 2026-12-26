"""Drops near-identical video frames before any model sees them."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

_PROBE_SIZE = (96, 96)
_PIXEL_DELTA = 24
# Keep a frame at least this often, even in a static shot, so slow change is not missed.
_MAX_GAP_SECONDS = 30.0


@dataclass(frozen=True)
class Frame:
    time: float
    path: Path
    change: float


def _thumbprint(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("L").resize(_PROBE_SIZE), dtype=np.int16)


def select_distinct(
    frames: list[tuple[float, Path]], *, change_ratio: float, max_frames: int
) -> list[Frame]:
    """Keep frames where enough pixels changed, then trim to the frame budget.

    A pixel-fraction measure catches local changes (a person walking in) that a
    whole-image hash or histogram tends to miss.
    """
    kept: list[Frame] = []
    previous: np.ndarray | None = None
    for time, path in frames:
        current = _thumbprint(path)
        change = (
            1.0 if previous is None else float((np.abs(current - previous) > _PIXEL_DELTA).mean())
        )
        if previous is None or change >= change_ratio or time - kept[-1].time >= _MAX_GAP_SECONDS:
            kept.append(Frame(time, path, change))
            previous = current
    if len(kept) <= max_frames:
        return kept
    # Over budget: always keep the first frame, then the largest visual changes.
    rest = sorted(kept[1:], key=lambda f: f.change, reverse=True)[: max_frames - 1]
    return sorted([kept[0], *rest], key=lambda f: f.time)
