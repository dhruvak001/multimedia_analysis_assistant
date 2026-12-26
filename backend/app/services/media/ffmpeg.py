"""Thin async wrappers around ffmpeg and ffprobe, always with a timeout.

`-protocol_whitelist` stops a crafted container or playlist from making ffmpeg
read other files over the network.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import CorruptMediaError

_SAFE = ("-protocol_whitelist", "file,pipe")


@dataclass(frozen=True)
class ProbeInfo:
    duration: float
    has_video: bool
    has_audio: bool
    width: int | None
    height: int | None


async def _run(args: list[str], timeout: float) -> tuple[int, bytes, str]:
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise CorruptMediaError("Media processing timed out.") from exc
    except asyncio.CancelledError:
        process.kill()
        await process.wait()
        raise
    return process.returncode or 0, stdout, stderr.decode("utf-8", "replace")


async def _ffmpeg(args: list[str], timeout: float, log_level: str = "error") -> str:
    code, _, stderr = await _run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", log_level, "-y", *args], timeout
    )
    if code != 0:
        raise CorruptMediaError("The file could not be decoded. It may be corrupted.")
    return stderr


async def probe(path: Path, timeout: float = 60) -> ProbeInfo:
    code, stdout, _ = await _run(
        [
            "ffprobe", "-v", "error", *_SAFE,
            "-show_entries", "format=duration:stream=codec_type,width,height,duration:"
            "stream_disposition=attached_pic",
            "-of", "json", str(path),
        ],
        timeout,
    )  # fmt: skip
    if code != 0:
        raise CorruptMediaError("The file could not be read. It may be corrupted.")
    data = json.loads(stdout or b"{}")
    streams = data.get("streams", [])
    video = next(
        (
            s for s in streams
            if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )  # fmt: skip
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = _float(data.get("format", {}).get("duration")) or max(
        (_float(s.get("duration")) for s in streams), default=0.0
    )
    if not video and not has_audio:
        raise CorruptMediaError("No audio or video stream was found in this file.")
    if duration <= 0:
        # Browser-recorded WebM often lacks a duration header: measure by decoding.
        duration = await _measure_duration(path, timeout)
    return ProbeInfo(
        duration=duration,
        has_video=video is not None,
        has_audio=has_audio,
        width=video.get("width") if video else None,
        height=video.get("height") if video else None,
    )


def _float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


async def _measure_duration(path: Path, timeout: float) -> float:
    stderr = await _ffmpeg([*_SAFE, "-i", str(path), "-f", "null", "-"], timeout, "info")
    matches = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if not matches:
        raise CorruptMediaError("The duration of this file could not be determined.")
    hours, minutes, seconds = matches[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


async def extract_audio(source: Path, target: Path, timeout: float) -> None:
    """16 kHz mono MP3: small enough to upload, good enough for speech recognition."""
    await _ffmpeg(
        [*_SAFE, "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", str(target)],
        timeout,
    )


async def cut_audio(
    source: Path, target: Path, start: float, seconds: float, timeout: float
) -> None:
    await _ffmpeg(
        [
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{seconds:.3f}",
            "-i",
            str(source),
            "-c",
            "copy",
            str(target),
        ],
        timeout,
    )


async def peak_volume_db(path: Path, timeout: float) -> float:
    stderr = await _ffmpeg(
        ["-i", str(path), "-af", "volumedetect", "-f", "null", "-"], timeout, "info"
    )
    match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?) dB", stderr)
    return float(match.group(1)) if match else -91.0


async def sample_frames(
    source: Path,
    out_dir: Path,
    *,
    interval: float,
    scene_threshold: float,
    max_side: int,
    timeout: float,
) -> list[tuple[float, Path]]:
    """One decoding pass: a frame every `interval` seconds, plus one at each scene change."""
    select = (
        f"isnan(prev_selected_t)+gte(t-prev_selected_t\\,{interval:.3f})"
        f"+gt(scene\\,{scene_threshold})*gte(t-prev_selected_t\\,0.5)"
    )
    scale = f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'"
    stderr = await _ffmpeg(
        [
            *_SAFE, "-i", str(source), "-an",
            "-vf", f"select='{select}',{scale},showinfo",
            "-fps_mode", "vfr", "-q:v", "4", str(out_dir / "frame_%05d.jpg"),
        ],
        timeout,
        "info",
    )  # fmt: skip
    times = [float(t) for t in re.findall(r"Parsed_showinfo.*?pts_time:\s*([\d.]+)", stderr)]
    frames = sorted(out_dir.glob("frame_*.jpg"))
    if not frames:
        raise CorruptMediaError("No frames could be decoded from this video.")
    return list(zip(times, frames, strict=False))
