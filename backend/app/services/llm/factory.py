"""Builds the configured provider behind the three interfaces in `base`.

To add a vendor, implement `ChatModel`, `Transcriber` and `Embedder` and add a
branch here. Nothing above this module knows which vendor is in use.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.config import Settings
from app.core.errors import ProviderConfigError
from app.services.llm.base import ChatModel, Embedder, ProviderGate, Transcriber


@dataclass(frozen=True)
class Providers:
    chat: ChatModel
    vision: ChatModel
    transcriber: Transcriber
    embedder: Embedder
    # Confirms the credentials work without spending any generation quota.
    verify: Callable[[], Awaitable[None]] | None = None


class _Unconfigured:
    """Stands in until a key is set, so the app starts and can say what is wrong."""

    name = "unconfigured"

    async def structured(self, **_: object) -> None:
        self._fail()

    async def transcribe(self, *_: object) -> None:
        self._fail()

    async def embed(self, *_: object) -> None:
        self._fail()

    @staticmethod
    def _fail() -> None:
        raise ProviderConfigError("No Gemini API key is set. Add GEMINI_API_KEY to .env.")


def build_providers(settings: Settings) -> Providers:
    if settings.llm_provider == "mock":
        from app.services.llm.mock import MockChat, MockEmbedder, MockTranscriber

        chat = MockChat()
        return Providers(chat, chat, MockTranscriber(), MockEmbedder())

    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    if not key:
        missing = _Unconfigured()
        return Providers(missing, missing, missing, missing)  # type: ignore[arg-type]

    from app.services.llm import gemini

    client = gemini.make_client(key, settings.gemini_base_url)
    gate = ProviderGate(
        "gemini",
        settings.model_concurrency,
        settings.model_timeout_seconds,
        settings.model_max_retries,
    )
    return Providers(
        chat=gemini.GeminiChat(client, settings.gemini_chat_model, gate),
        vision=gemini.GeminiChat(client, settings.gemini_vision_model, gate),
        transcriber=gemini.GeminiTranscriber(client, settings.gemini_transcribe_model, gate),
        embedder=gemini.GeminiEmbedder(
            client, settings.gemini_embed_model, settings.embedding_dimensions, gate
        ),
        verify=lambda: gemini.verify_access(client, settings.gemini_chat_model),
    )
