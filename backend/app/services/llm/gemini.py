"""Google Gemini: chat and vision, word-timestamped transcription, embeddings."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from google import genai
from google.genai import types

from app.core.errors import ProviderConfigError, ProviderError
from app.services.llm.base import (
    LabeledImage,
    ProviderGate,
    T,
    TranscriptPiece,
    schema_instructions,
    structured_with_repair,
)
from app.services.llm.speech import Word, words_to_pieces

log = logging.getLogger(__name__)

_EMBED_BATCH = 100
_DIARIZATION_LIMIT_SECONDS = 15 * 60


def make_client(api_key: str | None, base_url: str | None = None) -> genai.Client:
    if not api_key:
        raise ProviderConfigError("GEMINI_API_KEY is not set. Add it to your .env file.")
    # Word-level timestamps are documented for v1beta, so pin it.
    options = types.HttpOptions(api_version="v1beta", base_url=base_url)
    return genai.Client(api_key=api_key, http_options=options)


async def verify_access(client: genai.Client, model: str) -> None:
    """A metadata lookup: proves the key and model name work, at no quota cost."""
    try:
        await client.aio.models.get(model=model)
    except Exception as exc:
        status = getattr(exc, "code", None)
        if status in (400, 401, 403):
            raise ProviderConfigError(
                "Gemini rejected the API key. Check GEMINI_API_KEY in .env."
            ) from exc
        if status == 404:
            raise ProviderConfigError(f"This key has no access to the model {model}.") from exc
        raise ProviderError("Gemini could not be reached. Check the network connection.") from exc


class GeminiChat:
    def __init__(self, client: genai.Client, model: str, gate: ProviderGate) -> None:
        self.client, self.model, self.gate = client, model, gate
        self.name = f"gemini:{model}"

    async def structured(
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        images: Sequence[LabeledImage] = (),
    ) -> T:
        parts: list[Any] = []
        for image in images:
            parts.append(types.Part.from_text(text=image.label))
            parts.append(types.Part.from_bytes(data=image.jpeg, mime_type="image/jpeg"))
        config = types.GenerateContentConfig(
            system_instruction=f"{system}\n\n{schema_instructions(schema)}",
            response_mime_type="application/json",
            temperature=0.1,
        )

        async def request(text: str) -> str:
            async def call() -> str:
                response = await self.client.aio.models.generate_content(
                    model=self.model,
                    contents=[*parts, types.Part.from_text(text=text)],
                    config=config,
                )
                return response.text or ""

            return await self.gate.run("generation", call)

        return await structured_with_repair(request, prompt, schema)


def _seconds(value: Any) -> float | None:
    """Offsets arrive as duration strings such as '1.250s'."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).rstrip("s"))
    except ValueError:
        return None


class GeminiTranscriber:
    def __init__(self, client: genai.Client, model: str, gate: ProviderGate) -> None:
        self.client, self.model, self.gate = client, model, gate
        self.name = f"gemini:{model}"

    async def transcribe(self, path: Path, duration: float) -> list[TranscriptPiece]:
        uploaded = await self.gate.run(
            "audio upload",
            lambda: self.client.aio.files.upload(
                file=str(path), config=types.UploadFileConfig(mime_type="audio/mp3")
            ),
        )
        mode: dict[str, Any] = {"type": "verbatim", "timestamp_granularities": ["word"]}
        if duration <= _DIARIZATION_LIMIT_SECONDS:
            mode["diarization_mode"] = "speaker"
        try:
            response = await self.gate.run(
                "transcription",
                lambda: self.client.aio.interactions.create(
                    model=self.model,
                    input=[{"type": "audio", "uri": uploaded.uri, "mime_type": uploaded.mime_type}],
                    generation_config={"transcription_config": {"mode": mode}},
                ),
            )
        finally:
            # Remove the provider-side copy immediately rather than waiting for expiry.
            try:
                await self.client.aio.files.delete(name=uploaded.name or "")
            except Exception as exc:  # cleanup must not mask the real result
                log.warning("provider file cleanup failed", extra={"error": type(exc).__name__})
        return words_to_pieces(self._words(response))

    @staticmethod
    def _words(response: Any) -> list[Word]:
        words: list[Word] = []
        for step in getattr(response, "steps", None) or []:
            for content in getattr(step, "content", None) or []:
                for note in getattr(content, "annotations", None) or []:
                    if getattr(note, "type", None) != "word_info":
                        continue
                    start = _seconds(getattr(note, "start_offset", None))
                    end = _seconds(getattr(note, "end_offset", None))
                    text = (getattr(note, "text", "") or "").strip()
                    if start is None or end is None or not text:
                        continue
                    speaker = getattr(note, "speaker", None)
                    words.append(Word(start, end, text, str(speaker) if speaker else None))
        return words


class GeminiEmbedder:
    def __init__(
        self, client: genai.Client, model: str, dimensions: int, gate: ProviderGate
    ) -> None:
        self.client, self.model, self.dimensions, self.gate = client, model, dimensions, gate
        self.name = f"gemini:{model}:{dimensions}"

    async def embed(
        self, texts: list[str], kind: Literal["document", "query"]
    ) -> list[list[float]]:
        # gemini-embedding-2 takes the task as a text prefix instead of a task_type field.
        prefix = "task: search result | query: " if kind == "query" else "title: none | text: "
        vectors: list[list[float]] = []
        config = types.EmbedContentConfig(output_dimensionality=self.dimensions)
        for offset in range(0, len(texts), _EMBED_BATCH):
            batch = texts[offset : offset + _EMBED_BATCH]
            contents = [types.Content(parts=[types.Part.from_text(text=prefix + t)]) for t in batch]
            response = await self.gate.run(
                "embedding",
                lambda contents=contents: (  # type: ignore[misc]
                    self.client.aio.models.embed_content(
                        model=self.model, contents=contents, config=config
                    )
                ),
            )
            vectors.extend([list(e.values or []) for e in response.embeddings or []])
        return vectors
