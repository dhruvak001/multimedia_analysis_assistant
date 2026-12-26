from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from mcp import Client

from app.container import Container
from app.main import create_app
from app.mcp.server import BearerAuth, build_server
from tests.fakes import scripted_providers
from tests.integration.conftest import make_settings, new_conversation, upload

pytestmark = pytest.mark.integration


async def test_errors_share_one_shape(client: httpx.AsyncClient) -> None:
    missing = await client.get("/api/conversations/con_nope")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    invalid = await client.post("/api/conversations/con_nope/ask", json={"question": ""})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "validation_error"
    assert invalid.headers["x-request-id"]


async def test_health_and_config(client: httpx.AsyncClient) -> None:
    health = (await client.get("/api/health")).json()
    assert health["status"] == "ok", health
    config = (await client.get("/api/config")).json()
    assert config["mock"] is True and "Demo mode" in config["privacy_notice"]
    assert "mp4" in config["formats"]["video"]


async def test_api_key_and_rate_limit(database_name: str, tmp_path: Path) -> None:
    settings = make_settings(database_name, tmp_path, api_key="secret-key", rate_limit_per_minute=2)
    container = Container(settings, providers=scripted_providers())
    await container.startup()
    app = create_app(settings, container)
    app.state.container = container
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/conversations")).status_code == 401
        assert (await client.get("/api/health")).status_code == 200
        client.headers["x-api-key"] = "secret-key"
        conversation = await new_conversation(client)
        codes = []
        for _ in range(3):
            response = await client.post(
                f"/api/conversations/{conversation}/ask", json={"question": "hello"}
            )
            codes.append(response.status_code)
        assert codes[-1] == 429
        keys = [k async for k in container.redis.scan_iter(f"{container.cache.key('rate')}*")]
        await container.redis.delete(*keys)
    await container.shutdown()


async def test_queue_delivers_jobs_to_a_worker(database_name: str, tmp_path: Path) -> None:
    settings = make_settings(database_name, tmp_path, worker_mode="queue")
    container = Container(settings, providers=scripted_providers())
    await container.startup()
    app = create_app(settings, container)
    app.state.container = container
    stop = asyncio.Event()
    worker = asyncio.create_task(container.queue.consume(container.processor.process, 2, stop))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            conversation = await new_conversation(client)
            await upload(client, container, conversation, "IMG_4821.jpg")
            for _ in range(100):
                [media] = await container.media.list(conversation)
                if media.status == "ready":
                    break
                await asyncio.sleep(0.1)
            assert media.status == "ready", media
            assert await container.redis.xlen(container.queue.stream) == 0
    finally:
        stop.set()
        await worker
        await container.shutdown()


def _payload(result: object) -> object:
    content = result.structured_content  # type: ignore[attr-defined]
    if content is None:
        return json.loads(result.content[0].text)  # type: ignore[attr-defined]
    # Non-object results are wrapped as {"result": ...}.
    return content["result"] if set(content) == {"result"} else content


async def test_mcp_client_can_search_ask_and_cannot_self_approve(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "rec_0392.mp3")
    server = build_server(container, manage_lifecycle=False)

    async with Client(server) as mcp:
        names = {t.name for t in (await mcp.list_tools()).tools}
        assert {"list_conversations", "list_media", "search_media", "search_video_frames",
                "get_transcript", "ask_question", "get_evidence"} <= names  # fmt: skip
        assert not [n for n in names if "approve" in n or "decide" in n]

        listed = _payload(await mcp.call_tool("list_media", {"conversation_id": conversation}))
        media_id = listed[0]["media_id"]
        transcript = _payload(await mcp.call_tool("get_transcript", {"media_id": media_id}))
        assert any("deadline" in s["text"] for s in transcript["segments"])

        hits = _payload(
            await mcp.call_tool(
                "search_media", {"conversation_id": conversation, "query": "project deadline"}
            )
        )
        evidence = _payload(
            await mcp.call_tool("get_evidence", {"evidence_id": hits[0]["evidence_id"]})
        )
        assert evidence["filename"] == "rec_0392.mp3"

        answer = _payload(
            await mcp.call_tool(
                "ask_question",
                {"conversation_id": conversation, "question": "Who owns the testing plan?"},
            )
        )
        assert answer["citations"]

        refused = _payload(
            await mcp.call_tool("delete_conversation", {"conversation_id": conversation})
        )
        assert refused["status"] == "approval_required"
        assert (await client.get(f"/api/conversations/{conversation}")).status_code == 200
        status = _payload(
            await mcp.call_tool("get_approval_status", {"approval_id": refused["approval_id"]})
        )
        assert status["status"] == "pending"

        failure = await mcp.call_tool("list_media", {"conversation_id": "con_missing"})
        assert failure.is_error


async def test_mcp_http_requires_the_bearer_token() -> None:
    async def inner(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = BearerAuth(inner, "t0ken")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/mcp")).status_code == 401
        ok = await client.get("/mcp", headers={"authorization": "Bearer t0ken"})
        assert ok.status_code == 204
