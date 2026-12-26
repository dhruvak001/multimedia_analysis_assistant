"""The real provider adapters against a local stand-in that answers in each
vendor's documented response format. No network, no API key.

This proves request shapes and response parsing. It cannot prove that a vendor
accepts a model name or that answers are good: see the evaluation for that.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.errors import ProviderConfigError, ProviderQuotaError
from app.services.llm.base import LabeledImage
from app.services.llm.contracts import VisualBatch
from app.services.llm.factory import build_providers

DESCRIPTION = json.dumps({"items": [{"index": 1, "description": "A red car."}]})
WORDS = [("Hello", 0.5, 0.9), ("team.", 0.9, 1.4)]


class Vendor(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, bytes]] = []
    fail_with: int | None = None
    fail_detail = ""

    def log_message(self, *args: object) -> None:
        pass

    def _reply(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        type(self).requests.append((self.command, self.path, body))
        port = self.server.server_port  # type: ignore[attr-defined]
        path, status, extra = self.path, 200, {}
        out: dict = {}
        if self.fail_with:
            status = self.fail_with
            out = {"error": {"message": f"API key not valid {self.fail_detail}"}}
        # Gemini
        elif "generateContent" in path:
            out = {"candidates": [{"content": {"parts": [{"text": DESCRIPTION}]}}]}
        elif "batchEmbedContents" in path:
            count = len(json.loads(body)["requests"])
            out = {"embeddings": [{"values": [1.0, 0.0]}] * count}
        elif "upload_id" in path:
            out = {"file": {"name": "files/a", "uri": "http://v/files/a", "mimeType": "audio/mp3"}}
            extra = {"x-goog-upload-status": "final"}
        elif path.startswith("/upload/"):
            extra = {
                "x-goog-upload-url": f"http://127.0.0.1:{port}/upload/v1beta/files?upload_id=1",
                "x-goog-upload-status": "active",
            }
        elif path.endswith("/interactions"):
            notes = [
                {"type": "word_info", "text": w, "start_offset": f"{s}s", "end_offset": f"{e}s",
                 "speaker": "spk_1", "start_index": 0, "end_index": 1}
                for w, s, e in WORDS
            ]  # fmt: skip
            out = {
                "id": "i", "status": "completed", "created": "2026-01-01T00:00:00Z",
                "updated": "2026-01-01T00:00:00Z", "model": "m",
                "steps": [{"type": "model_output", "content": [
                    {"type": "text", "text": "Hello team.", "annotations": notes}]}],
            }  # fmt: skip
        data = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        for name, value in extra.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_PUT = do_GET = do_DELETE = _reply


@pytest.fixture
def vendor() -> Iterator[str]:
    Vendor.requests, Vendor.fail_with, Vendor.fail_detail = [], None, ""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Vendor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def providers_for(url: str):
    return build_providers(
        Settings(  # type: ignore[call-arg]
            _env_file=None, llm_provider="gemini", gemini_api_key="k",
            gemini_base_url=url, embedding_dimensions=2, model_max_retries=0,
        )
    )  # fmt: skip


def sent(fragment: str) -> str:
    return next(b.decode(errors="ignore") for _, p, b in Vendor.requests if fragment in p)


async def test_adapter_round_trip(vendor: str, tmp_path: Path) -> None:
    providers = providers_for(vendor)
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3" + b"0" * 100)

    seen = await providers.vision.structured(
        system="s", prompt="p", schema=VisualBatch, images=[LabeledImage("Image 1", b"jpg")]
    )
    assert seen.items[0].description == "A red car."

    assert await providers.embedder.embed(["a", "b"], "document") == [[1.0, 0.0], [1.0, 0.0]]

    pieces = await providers.transcriber.transcribe(audio, 2.0)
    assert [(p.text, p.start, p.end) for p in pieces] == [("Hello team.", 0.5, 1.4)]


async def test_requests_match_the_documented_shape(vendor: str, tmp_path: Path) -> None:
    providers = providers_for(vendor)
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3" + b"0" * 100)
    await providers.embedder.embed(["where"], "query")
    await providers.transcriber.transcribe(audio, 2.0)

    assert "task: search result | query: where" in sent("batchEmbedContents")
    request = json.loads(sent("/interactions"))
    mode = request["generation_config"]["transcription_config"]["mode"]
    assert mode["timestamp_granularities"] == ["word"] and mode["diarization_mode"] == "speaker"
    assert all(p.startswith(("/v1beta/", "/upload/v1beta/")) for _, p, _ in Vendor.requests)
    assert any(m == "DELETE" for m, _, _ in Vendor.requests), "uploaded audio must be removed"


async def test_a_rejected_key_is_reported_clearly(vendor: str) -> None:
    Vendor.fail_with = 401
    with pytest.raises(ProviderConfigError, match="API key"):
        await providers_for(vendor).embedder.embed(["a"], "query")
    verify = providers_for(vendor).verify
    assert verify
    with pytest.raises(ProviderConfigError, match="rejected"):
        await verify()


async def test_missing_key_still_starts_and_explains() -> None:
    providers = build_providers(Settings(_env_file=None, llm_provider="gemini"))  # type: ignore[call-arg]
    with pytest.raises(ProviderConfigError, match="GEMINI_API_KEY"):
        await providers.embedder.embed(["a"], "query")


@pytest.mark.parametrize(
    ("quota", "message"),
    [("GenerateRequestsPerDayPerProject", "used up"), ("PerMinute", "rate limiting")],
)
async def test_quota_errors_are_explained(vendor: str, quota: str, message: str) -> None:
    Vendor.fail_with, Vendor.fail_detail = 429, quota
    with pytest.raises(ProviderQuotaError, match=message):
        await providers_for(vendor).embedder.embed(["a"], "query")
    assert len(Vendor.requests) == 1
