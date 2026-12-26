"""Offline stand-ins for tests and UI work. NOT AI: nothing here understands media.

Every output says "[mock]", is derived only from measurable file properties or
word overlap, and the provider is rejected when APP_ENV=production.
"""

from __future__ import annotations

import hashlib
import io
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from PIL import Image, ImageStat

from app.services.llm.base import LabeledImage, T, TranscriptPiece, count_model_call
from app.services.llm.contracts import (
    AnswerDraft,
    Claim,
    QueryPlan,
    ToolCall,
    VisualBatch,
    VisualDescription,
)

_COLOURS = {
    "red": (200, 40, 40),
    "green": (40, 160, 60),
    "blue": (40, 80, 200),
    "yellow": (230, 200, 50),
    "white": (235, 235, 235),
    "black": (25, 25, 25),
    "grey": (128, 128, 128),
}


def _describe(image: LabeledImage, index: int) -> VisualDescription:
    picture = Image.open(io.BytesIO(image.jpeg)).convert("RGB")
    mean = ImageStat.Stat(picture.resize((32, 32))).mean
    colour = min(_COLOURS, key=lambda name: math.dist(mean, _COLOURS[name]))
    return VisualDescription(
        index=index,
        description=(
            f"[mock] {picture.width}x{picture.height} picture, mostly {colour}. "
            "No content analysis was performed."
        ),
    )


def _plan(prompt: str) -> QueryPlan:
    question = prompt.rsplit("QUESTION:", 1)[-1].strip()
    lowered = question.lower()
    if re.search(r"\b(delete|remove)\b.*\bconversation\b", lowered):
        return QueryPlan(intent="delete_conversation", standalone_question=question)
    if re.search(r"\b(delete|remove)\b", lowered):
        aliases = re.findall(r"\bM\d+\b", question)
        return QueryPlan(intent="delete_media", standalone_question=question, target_media=aliases)
    if re.search(r"\bexport\b", lowered):
        return QueryPlan(intent="export_conversation", standalone_question=question)
    if re.search(r"\b(summari[sz]e|overview|everything)\b", lowered):
        return QueryPlan(
            intent="overview",
            standalone_question=question,
            tool_calls=[ToolCall(tool="get_media_overview")],
        )
    return QueryPlan(
        standalone_question=question,
        tool_calls=[ToolCall(tool="search_media", query=question)],
    )


def _answer(prompt: str) -> AnswerDraft:
    evidence = re.findall(r"^\[(E\d+)\][^\n]*\n(.*)$", prompt, re.MULTILINE)
    if not evidence:
        return AnswerDraft(verdict="insufficient", missing="[mock] No evidence was retrieved.")
    return AnswerDraft(
        verdict="partial",
        claims=[
            Claim(text=f"[mock] Closest indexed evidence: {text.strip()[:160]}", evidence=[ref])
            for ref, text in evidence[:3]
        ],
        missing="[mock] Mock mode cannot interpret evidence. Configure a real provider.",
    )


class MockChat:
    name = "mock:chat"

    async def structured(
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        images: Sequence[LabeledImage] = (),
    ) -> T:
        count_model_call()
        result: object
        if schema is VisualBatch:
            result = VisualBatch(items=[_describe(img, i + 1) for i, img in enumerate(images)])
        elif schema is QueryPlan:
            result = _plan(prompt)
        elif schema is AnswerDraft:
            result = _answer(prompt)
        else:
            raise NotImplementedError(f"mock has no response for {schema.__name__}")
        return result  # type: ignore[return-value]


class MockTranscriber:
    name = "mock:transcribe"

    async def transcribe(self, path: Path, duration: float) -> list[TranscriptPiece]:
        count_model_call()
        step = 10.0
        return [
            TranscriptPiece(
                start=i * step,
                end=min((i + 1) * step, duration),
                text=f"[mock] speech between {i * step:.0f}s and "
                f"{min((i + 1) * step, duration):.0f}s was not transcribed.",
            )
            for i in range(max(1, math.ceil(duration / step)))
        ]


class MockEmbedder:
    """Hashed bag-of-words: overlapping words give similar vectors, nothing more."""

    name = "mock:embed"
    dimensions = 256

    async def embed(
        self, texts: list[str], kind: Literal["document", "query"]
    ) -> list[list[float]]:
        count_model_call()
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                digest = hashlib.blake2b(word.rstrip("s").encode(), digest_size=4).digest()
                vector[int.from_bytes(digest, "big") % self.dimensions] += 1.0
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            vectors.append([v / norm for v in vector])
        return vectors
