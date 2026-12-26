from __future__ import annotations

import httpx
import pytest

from app.container import Container
from tests.fakes import SAMPLES, TRUTH
from tests.integration.conftest import new_conversation, upload

pytestmark = pytest.mark.integration

ALL = ["IMG_4821.jpg", "IMG_4822.png", "IMG_4823.webp", "clip_0017.mp4", "clip_0018.mp4",
       "rec_0392.mp3"]  # fmt: skip


async def test_every_media_type_is_processed_and_originals_are_removed(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, *ALL)

    assert {m["status"] for m in media.values()} == {"ready"}, media
    assert media["clip_0017.mp4"]["kind"] == "video"
    assert media["rec_0392.mp3"]["kind"] == "audio"
    assert media["clip_0018.mp4"]["has_audio"] is False
    assert "no audio" in " ".join(media["clip_0018.mp4"]["warnings"]).lower()
    assert media["clip_0017.mp4"]["duration"] == pytest.approx(30, abs=0.2)
    assert not [p for p in container.staging.root.iterdir() if p.is_file()]


async def test_video_frames_follow_the_events(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, "clip_0017.mp4")
    segments = await container.segments.for_media(media["clip_0017.mp4"]["id"])
    frames = [s for s in segments if s.kind == "video_frame"]

    starts = [f.start for f in frames]
    assert starts == sorted(starts)
    assert starts[0] == 0
    # Sampling must notice the entrance (8 s), the box (20 s) and the exit (24-28 s).
    for moment in (8, 20, 26):
        assert any(abs(start - moment) <= 2.1 for start in starts), (moment, starts)
    # Static stretches are collapsed rather than sent to the model again and again.
    assert len(frames) < 16
    assert all(f.thumbnail_id and f.end >= f.start for f in frames)
    # The blue shirt first appears in a frame at or after 8 s.
    first_blue = next(f for f in frames if "blue shape" in f.text and f.start > 1)
    assert 8 <= first_blue.start <= 10.5


async def test_spoken_lines_carry_the_frame_on_screen(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, "clip_0017.mp4")
    segments = await container.segments.for_media(media["clip_0017.mp4"]["id"])
    frames = [s for s in segments if s.kind == "video_frame"]
    for line in (s for s in segments if s.kind == "video_transcript"):
        current = [f for f in frames if f.start <= line.start][-1]
        assert line.thumbnail_id == current.thumbnail_id


async def test_transcript_timestamps_are_preserved(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, "rec_0392.mp3")
    segments = await container.segments.for_media(media["rec_0392.mp3"]["id"])
    deadline = next(s for s in segments if "deadline" in s.text)
    expected = next(s for s in TRUTH["rec_0392.mp3"]["speech"] if "deadline" in s["text"])
    assert deadline.start == pytest.approx(expected["start"], abs=0.01)
    assert deadline.end == pytest.approx(expected["end"], abs=0.01)


async def test_bad_files_fail_individually(client: httpx.AsyncClient, container: Container) -> None:
    conversation = await new_conversation(client)
    response = await client.post(
        f"/api/conversations/{conversation}/media",
        files=[
            ("files", ("notes.txt", b"hello")),
            ("files", ("fake.jpg", b"this is not a jpeg at all")),
            ("files", ("empty.mp3", b"")),
            ("files", ("broken.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 200)),
            ("files", ("IMG_4821.jpg", (SAMPLES / "IMG_4821.jpg").read_bytes())),
        ],
    )
    await container.drain()
    results = {r["filename"]: r for r in response.json()["results"]}
    assert results["notes.txt"]["error_code"] == "unsupported_media"
    assert results["fake.jpg"]["error_code"] == "unsupported_media"
    assert results["empty.mp3"]["error_code"] == "validation_error"
    listed = (await client.get(f"/api/conversations/{conversation}/media")).json()["media"]
    states = {m["filename"]: m for m in listed}
    assert states["broken.mp4"]["status"] == "failed" and states["broken.mp4"]["error"]
    assert states["IMG_4821.jpg"]["status"] == "ready"
    assert not [p for p in container.staging.root.iterdir() if p.is_file()]


async def test_duplicates_are_ignored_and_derived_data_is_reused(
    client: httpx.AsyncClient, container: Container
) -> None:
    first = await new_conversation(client)
    original = (await upload(client, container, first, "clip_0017.mp4"))["clip_0017.mp4"]
    again = await client.post(
        f"/api/conversations/{first}/media",
        files=[("files", ("renamed.mp4", (SAMPLES / "clip_0017.mp4").read_bytes()))],
    )
    assert again.json()["results"][0]["duplicate"] is True

    second = await new_conversation(client)
    copy = (await upload(client, container, second, "clip_0017.mp4"))["clip_0017.mp4"]
    assert copy["reused"] is True and copy["model_calls"] == 0
    assert copy["segment_count"] == original["segment_count"]
    mine = await container.segments.for_media(copy["id"])
    assert all(s.conversation_id == second and s.embedding for s in mine)
