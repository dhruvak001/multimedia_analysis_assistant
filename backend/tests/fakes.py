"""Scripted model providers for tests. Real pipeline, real databases, predictable models."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from PIL import Image

from app.services.llm.base import LabeledImage, T, TranscriptPiece, count_model_call
from app.services.llm.contracts import VisualBatch, VisualDescription
from app.services.llm.factory import Providers
from app.services.llm.mock import MockChat, MockEmbedder

SAMPLES = Path(__file__).resolve().parents[2] / "sample_data"
TRUTH = json.loads((SAMPLES / "ground_truth.json").read_text())


def _pixel_facts(image: LabeledImage, index: int) -> VisualDescription:
    """Describes the synthetic samples from their pixels, so results track real content."""
    picture = Image.open(io.BytesIO(image.jpeg)).convert("RGB").resize((160, 90))
    counts = {"red": 0, "blue": 0, "green": 0, "dark": 0}
    raw = picture.tobytes()
    for r, g, b in zip(raw[0::3], raw[1::3], raw[2::3], strict=True):
        if r > 160 and g < 80 and b < 80:
            counts["red"] += 1
        elif b > 160 and r < 80 and g < 130:
            counts["blue"] += 1
        elif g > 110 and r < 90 and b < 110:
            counts["green"] += 1
        elif r < 60 and g < 60 and b < 60:
            counts["dark"] += 1
    seen = [colour for colour, n in counts.items() if n > 80 and colour != "dark"]
    return VisualDescription(
        index=index,
        description=f"A scene containing {' and '.join(seen) or 'muted'} shapes.",
        objects=[f"{colour} shape" for colour in seen],
    )


class ScriptedChat:
    """Behaves like the mock unless a test queues a specific reply for a schema."""

    name = "scripted:chat"

    def __init__(self) -> None:
        self.fallback = MockChat()
        self.queued: dict[type, list] = {}
        self.prompts: list[tuple[str, str]] = []

    def queue(self, *replies: object) -> None:
        for reply in replies:
            self.queued.setdefault(type(reply) if not callable(reply) else reply.schema, []).append(
                reply
            )

    async def structured(
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        images: Sequence[LabeledImage] = (),
    ) -> T:
        self.prompts.append((schema.__name__, prompt))
        if self.queued.get(schema):
            count_model_call()
            return self.queued[schema].pop(0)
        if schema is VisualBatch:
            count_model_call()
            return VisualBatch(items=[_pixel_facts(img, i + 1) for i, img in enumerate(images)])  # type: ignore[return-value]
        return await self.fallback.structured(
            system=system, prompt=prompt, schema=schema, images=images
        )


class ScriptedTranscriber:
    """Returns the known script of whichever sample has this duration."""

    name = "scripted:transcribe"

    def __init__(self, on_call: Callable[[], None] | None = None) -> None:
        self.on_call = on_call

    async def transcribe(self, path: Path, duration: float) -> list[TranscriptPiece]:
        count_model_call()
        for facts in TRUTH.values():
            if facts.get("speech") and abs(facts["duration"] - duration) < 0.5:
                return [TranscriptPiece(s["start"], s["end"], s["text"]) for s in facts["speech"]]
        return []


def scripted_providers() -> Providers:
    chat = ScriptedChat()
    return Providers(
        chat=chat, vision=chat, transcriber=ScriptedTranscriber(), embedder=MockEmbedder()
    )
