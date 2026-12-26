"""Per-type pipelines: a staged file goes in, evidence segments come out."""

from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import Settings
from app.core.errors import CorruptMediaError
from app.models.domain import Media, MediaKind, Segment, SegmentKind
from app.services.llm import prompts
from app.services.llm.base import LabeledImage
from app.services.llm.contracts import VisualBatch, VisualDescription
from app.services.llm.factory import Providers
from app.services.media import ffmpeg, images, sampling
from app.services.media.speech import chunk_pieces, transcribe_track

Progress = Callable[[str, float], Awaitable[None]]
SaveThumbnail = Callable[[bytes], Awaitable[str | None]]


@dataclass
class Extraction:
    kind: MediaKind
    segments: list[Segment] = field(default_factory=list)
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool | None = None
    thumbnail_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)


class _Timer:
    def __init__(self, sink: dict[str, int], name: str) -> None:
        self.sink, self.name = sink, name

    def __enter__(self) -> None:
        self.started = time.perf_counter()

    def __exit__(self, *exc: object) -> None:
        self.sink[self.name] = int((time.perf_counter() - self.started) * 1000)


def clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _attach_frames(segments: list[Segment]) -> None:
    """Give each spoken line the thumbnail of the frame visible when it starts."""
    frames = [s for s in segments if s.kind == SegmentKind.VIDEO_FRAME]
    for line in segments:
        if line.kind != SegmentKind.VIDEO_SPEECH:
            continue
        shown = [f for f in frames if (f.start or 0) <= (line.start or 0)]
        frame = shown[-1] if shown else (frames[0] if frames else None)
        line.thumbnail_id = frame.thumbnail_id if frame else None


class Extractor:
    def __init__(self, settings: Settings, providers: Providers) -> None:
        self.settings, self.providers = settings, providers

    async def extract(
        self, media: Media, path: Path, save_thumbnail: SaveThumbnail, progress: Progress
    ) -> Extraction:
        if media.kind == MediaKind.IMAGE:
            return await self._image(media, path, save_thumbnail, progress)
        with tempfile.TemporaryDirectory(dir=self.settings.staging_dir) as work:
            info = await ffmpeg.probe(path)
            is_video = info.has_video and media.kind == MediaKind.VIDEO
            if media.kind == MediaKind.VIDEO and not info.has_video:
                is_video = False  # e.g. an audio-only MP4
            limit = self.settings.max_video_seconds if is_video else self.settings.max_audio_seconds
            if info.duration > limit:
                raise CorruptMediaError(
                    f"This file is {clock(info.duration)} long; the limit is {clock(limit)}."
                )
            result = Extraction(
                kind=MediaKind.VIDEO if is_video else MediaKind.AUDIO,
                duration=info.duration,
                width=info.width if is_video else None,
                height=info.height if is_video else None,
                has_audio=info.has_audio,
            )
            tasks = []
            await progress("Analysing media", 0.15)
            if is_video:
                tasks.append(self._frames(media, path, Path(work), result, save_thumbnail))
            if info.has_audio:
                tasks.append(self._speech(media, path, Path(work), result, is_video))
            elif is_video:
                result.warnings.append("This video has no audio track.")
            # Frames and speech are independent, so they run side by side.
            async with asyncio.TaskGroup() as group:
                for task in tasks:
                    group.create_task(task)
            result.segments.sort(key=lambda s: (s.start or 0, s.kind))
            _attach_frames(result.segments)
            return result

    async def _describe(self, batch: list[LabeledImage], note: str) -> list[VisualDescription]:
        prompt = f"{note}\nDescribe all {len(batch)} labelled image(s)."
        reply = await self.providers.vision.structured(
            system=prompts.VISION_SYSTEM, prompt=prompt, schema=VisualBatch, images=batch
        )
        if len(reply.items) == len(batch):
            return reply.items
        by_index = {item.index: item for item in reply.items}
        if len(batch) > 1 and not all(i + 1 in by_index for i in range(len(batch))):
            # A model that skips items would shift timestamps: retry one image at a time.
            singles = await asyncio.gather(*(self._describe([image], note) for image in batch))
            return [s[0] for s in singles]
        if not reply.items:
            raise CorruptMediaError("The vision model returned no description.")
        return [by_index.get(i + 1, reply.items[0]) for i in range(len(batch))]

    async def _image(
        self, media: Media, path: Path, save_thumbnail: SaveThumbnail, progress: Progress
    ) -> Extraction:
        result = Extraction(kind=MediaKind.IMAGE)
        with _Timer(result.timings_ms, "decode"):
            picture = await asyncio.to_thread(
                images.load_image, path, self.settings.max_image_pixels
            )
        result.width, result.height = picture.size
        await progress("Describing image", 0.3)
        with _Timer(result.timings_ms, "vision"):
            jpeg = await asyncio.to_thread(images.to_jpeg, picture, images.MODEL_SIDE)
            [description] = await self._describe([LabeledImage("Image 1", jpeg)], "")
        result.thumbnail_id = await save_thumbnail(
            images.to_jpeg(picture, images.THUMBNAIL_SIDE, 75)
        )
        result.segments.append(
            Segment(
                conversation_id=media.conversation_id,
                media_id=media.id,
                kind=SegmentKind.IMAGE,
                text=description.searchable_text(),
                thumbnail_id=result.thumbnail_id,
            )
        )
        return result

    async def _frames(
        self,
        media: Media,
        path: Path,
        work: Path,
        result: Extraction,
        save_thumbnail: SaveThumbnail,
    ) -> None:
        cfg = self.settings
        duration = result.duration or 0.0
        with _Timer(result.timings_ms, "frame_sampling"):
            frame_dir = work / "frames"
            frame_dir.mkdir()
            interval = max(cfg.video_frame_interval_seconds, duration / (cfg.video_max_frames * 2))
            raw = await ffmpeg.sample_frames(
                path,
                frame_dir,
                interval=interval,
                scene_threshold=cfg.video_scene_threshold,
                max_side=cfg.video_frame_max_side,
                timeout=cfg.ffmpeg_timeout_seconds,
            )
            frames = await asyncio.to_thread(
                sampling.select_distinct,
                raw,
                change_ratio=cfg.video_change_ratio,
                max_frames=cfg.video_max_frames,
            )
        size = max(1, cfg.video_frame_batch_size)
        batches = [frames[i : i + size] for i in range(0, len(frames), size)]

        async def describe(batch: list[sampling.Frame]) -> list[VisualDescription]:
            labelled = [
                LabeledImage(f"Frame {i + 1} (at {clock(f.time)})", f.path.read_bytes())
                for i, f in enumerate(batch)
            ]
            return await self._describe(labelled, prompts.VIDEO_FRAMES_NOTE)

        with _Timer(result.timings_ms, "vision"):
            described = [d for part in await asyncio.gather(*map(describe, batches)) for d in part]

        for position, (frame, description) in enumerate(zip(frames, described, strict=True)):
            picture = images.load_image(frame.path, cfg.max_image_pixels)
            thumb = await save_thumbnail(images.to_jpeg(picture, images.THUMBNAIL_SIDE, 70))
            end = frames[position + 1].time if position + 1 < len(frames) else duration
            result.thumbnail_id = result.thumbnail_id or thumb
            result.segments.append(
                Segment(
                    conversation_id=media.conversation_id,
                    media_id=media.id,
                    kind=SegmentKind.VIDEO_FRAME,
                    start=round(frame.time, 2),
                    end=round(max(end, frame.time), 2),
                    text=description.searchable_text(),
                    thumbnail_id=thumb,
                )
            )

    async def _speech(
        self, media: Media, path: Path, work: Path, result: Extraction, is_video: bool
    ) -> None:
        with _Timer(result.timings_ms, "transcription"):
            pieces, warnings = await transcribe_track(
                path,
                work,
                result.duration or 0.0,
                self.providers.transcriber,
                self.settings.ffmpeg_timeout_seconds,
            )
        result.warnings.extend(warnings)
        kind = SegmentKind.VIDEO_SPEECH if is_video else SegmentKind.AUDIO_SPEECH
        result.segments.extend(
            Segment(
                conversation_id=media.conversation_id,
                media_id=media.id,
                kind=kind,
                start=round(chunk.start, 2),
                end=round(chunk.end, 2),
                text=chunk.text,
                speaker=chunk.speaker,
            )
            for chunk in chunk_pieces(pieces)
        )
