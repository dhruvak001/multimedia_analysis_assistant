"""Provider-neutral interfaces for the three model capabilities.

Everything above this layer depends only on `ChatModel`, `Transcriber` and
`Embedder`, so swapping a vendor is a configuration change.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from app.core.errors import ProviderConfigError, ProviderError, ProviderQuotaError

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")


@dataclass(frozen=True)
class LabeledImage:
    label: str
    jpeg: bytes


@dataclass(frozen=True)
class TranscriptPiece:
    """A span of speech with timestamps in seconds from the start of the file."""

    start: float
    end: float
    text: str
    speaker: str | None = None


class ChatModel(Protocol):
    name: str

    async def structured(
        self,
        *,
        system: str,
        prompt: str,
        schema: type[T],
        images: Sequence[LabeledImage] = (),
    ) -> T: ...


class Transcriber(Protocol):
    name: str

    async def transcribe(self, path: Path, duration: float) -> list[TranscriptPiece]: ...


class Embedder(Protocol):
    name: str

    async def embed(
        self, texts: list[str], kind: Literal["document", "query"]
    ) -> list[list[float]]: ...


@dataclass
class CallStats:
    calls: int = 0


call_stats: ContextVar[CallStats | None] = ContextVar("call_stats", default=None)


# Lets whoever is waiting on a call say why it has paused.
wait_listener: ContextVar[Callable[[int], Awaitable[None]] | None] = ContextVar(
    "wait_listener", default=None
)


def count_model_call() -> None:
    stats = call_stats.get()
    if stats is not None:
        stats.calls += 1


_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_CONFIG_STATUS = {401, 403, 404}
_RETRY_DELAY = re.compile(r"""(?:retryDelay['"]?:\s*['"]|retry in )(\d+(?:\.\d+)?)\s*s""", re.I)
_MAX_WAIT_SECONDS = 65.0


def retry_wait(status: int | None, detail: str, attempt: int) -> float:
    """Seconds to wait before retrying. A 429 usually says how long."""
    if status == 429 and (asked := _RETRY_DELAY.search(detail)):
        return min(float(asked.group(1)) + 1, _MAX_WAIT_SECONDS)
    if status == 429:
        return min(10.0 * (attempt + 1), _MAX_WAIT_SECONDS)
    return min(2.0**attempt, 20.0)


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
    return None


class ProviderGate:
    """Bounded concurrency, timeout and exponential backoff for every model call."""

    def __init__(self, provider: str, concurrency: int, timeout: float, retries: int) -> None:
        self.provider = provider
        self.timeout = timeout
        self.retries = retries
        self._semaphore = asyncio.Semaphore(concurrency)

    async def run(self, operation: str, call: Callable[[], Awaitable[R]]) -> R:
        for attempt in range(self.retries + 1):
            try:
                async with self._semaphore:
                    count_model_call()
                    log.info("model call", extra={"operation": operation})
                    return await asyncio.wait_for(call(), self.timeout)
            except (ProviderError, PydanticValidationError):
                raise
            except Exception as exc:  # SDKs raise many unrelated types
                status = _status_of(exc)
                if status == 429 and "PerDay" in str(exc):
                    raise ProviderQuotaError(
                        "Today's Gemini quota for this key is used up. "
                        "It resets at midnight Pacific time."
                    ) from exc
                if status in _CONFIG_STATUS or (status == 400 and "api key" in str(exc).lower()):
                    raise ProviderConfigError(
                        f"The {self.provider} provider rejected the request (HTTP {status}). "
                        "Check the API key and model names in your .env file."
                    ) from exc
                transient = (
                    status in _TRANSIENT_STATUS
                    or isinstance(exc, (TimeoutError, ConnectionError))
                    or type(exc).__name__
                    in {"APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout"}
                )
                if not transient or attempt == self.retries:
                    log.warning(
                        "model call failed",
                        extra={
                            "provider": self.provider,
                            "operation": operation,
                            "error_type": type(exc).__name__,
                            "status": status,
                        },
                    )
                    hint = " It timed out." if isinstance(exc, TimeoutError) else ""
                    if type(exc).__name__ in {"APIConnectionError", "ConnectError"}:
                        hint = " It could not be reached."
                    if status == 429:
                        raise ProviderQuotaError(
                            "Gemini is rate limiting this key. Wait a minute and try again."
                        ) from exc
                    raise ProviderError(
                        f"The {self.provider} provider failed during {operation}.{hint}"
                    ) from exc
                wait = retry_wait(status, str(exc), attempt)
                log.info(
                    "waiting to retry model call",
                    extra={"operation": operation, "status": status, "seconds": round(wait)},
                )
                if status == 429 and (notify := wait_listener.get()):
                    await notify(round(wait))
                await asyncio.sleep(wait + random.random())
        raise AssertionError("unreachable")


def schema_instructions(schema: type[BaseModel]) -> str:
    return (
        "Respond with a single JSON object that validates against this JSON Schema. "
        "No markdown fences, no commentary.\n" + json.dumps(schema.model_json_schema())
    )


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_as(text: str, schema: type[T]) -> T:
    cleaned = _FENCE.sub("", text or "").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    return schema.model_validate_json(cleaned)


async def structured_with_repair(
    request: Callable[[str], Awaitable[str]], prompt: str, schema: type[T]
) -> T:
    """One repair round-trip when a model returns JSON that does not match the schema."""
    text = await request(prompt)
    try:
        return parse_json_as(text, schema)
    except PydanticValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]
        )
        repaired = await request(
            f"{prompt}\n\nYour previous reply was rejected: {problems}. Return corrected JSON only."
        )
        try:
            return parse_json_as(repaired, schema)
        except PydanticValidationError as second:
            raise ProviderError("The model returned an unreadable response twice.") from second
