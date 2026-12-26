"""Failure and abuse cases: each one was a way to lose data or leave it stuck."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from app.container import Container
from app.core.config import Settings
from app.main import create_app
from app.models.domain import utcnow
from app.services.llm.contracts import QueryPlan
from tests.fakes import SAMPLES, ScriptedChat, scripted_providers
from tests.integration.conftest import make_settings, new_conversation, upload

pytestmark = pytest.mark.integration


async def checkpoints(container: Container) -> int:
    return await container.db.client[container.settings.mongo_db]["checkpoints"].count_documents({})


async def test_unknown_host_headers_are_refused(client: httpx.AsyncClient) -> None:
    rebound = await client.get("/api/conversations", headers={"host": "evil.example:8000"})
    assert rebound.status_code == 400


async def test_uploads_are_authenticated_before_the_body_is_read(
    database_name: str, tmp_path: Path
) -> None:
    settings = make_settings(database_name, tmp_path, api_key="secret", max_request_mb=1)
    container = Container(settings, providers=scripted_providers())
    await container.startup()
    app = create_app(settings, container)
    app.state.container = container
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        anonymous = await http.post("/api/conversations/x/media", files=[("files", ("a", b"1"))])
        assert anonymous.status_code == 401
        http.headers["x-api-key"] = "secret"
        big = await http.post(
            "/api/conversations/x/media", files=[("files", ("a.jpg", b"0" * 2_000_000))]
        )
        assert big.status_code == 413
    assert not [p for p in settings.staging_dir.iterdir() if p.is_file()]
    await container.shutdown()


async def test_a_job_that_times_out_is_marked_failed(
    client: httpx.AsyncClient, container: Container, settings: Settings
) -> None:
    async def stuck(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(30)

    async def never_reuse(media: object) -> bool:
        return False

    container.processor._reuse = never_reuse  # type: ignore[method-assign]
    container.processor.extractor.extract = stuck  # type: ignore[method-assign]
    settings.job_timeout_seconds = 1
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, "IMG_4821.jpg")
    assert media["IMG_4821.jpg"]["status"] == "failed"
    assert "too long" in media["IMG_4821.jpg"]["error"]


async def test_removal_during_processing_leaves_no_evidence(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)

    store = container.segments.replace_for_media

    async def store_then_lose_the_file(media_id, segments):  # type: ignore[no-untyped-def]
        await store(media_id, segments)
        await container.media.delete(media_id)
        raise RuntimeError("failed after the file was removed")

    async def never_reuse(media: object) -> bool:
        return False

    container.processor._reuse = never_reuse  # type: ignore[method-assign]
    container.segments.replace_for_media = store_then_lose_the_file  # type: ignore[method-assign]
    await client.post(
        f"/api/conversations/{conversation}/media",
        files=[("files", ("clip_0017.mp4", (SAMPLES / "clip_0017.mp4").read_bytes()))],
    )
    await container.drain()
    assert await container.segments.for_conversation(conversation) == []


async def test_nothing_of_a_deleted_conversation_is_left(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "IMG_4821.jpg")
    await client.post(f"/api/conversations/{conversation}/ask", json={"question": "what is it"})
    forgotten = (await client.post(f"/api/conversations/{conversation}/export")).json()["approval"]
    final = (await client.delete(f"/api/conversations/{conversation}")).json()["approval"]
    await client.post(f"/api/approvals/{final['id']}/decision", json={"approved": True})

    run = forgotten["id"].removeprefix("apr_")
    database = container.db.client[container.settings.mongo_db]
    assert await database["checkpoints"].count_documents({"thread_id": run}) == 0
    assert [a.id for a in await container.approvals.list(conversation)] == [final["id"]]
    assert await container.segments.for_conversation(conversation) == []
    assert not [k async for k in container.redis.scan_iter(f"*answer:{conversation}:*")]


async def test_a_failed_question_keeps_no_agent_state(
    client: httpx.AsyncClient, container: Container, chat: ScriptedChat
) -> None:
    conversation = await new_conversation(client)
    before = await checkpoints(container)

    async def broken(**kwargs: object) -> QueryPlan:
        raise RuntimeError("provider exploded")

    chat.structured = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await container.questions.ask(conversation, "secret question")
    assert await checkpoints(container) == before
    assert await container.messages.list(conversation) == []


async def test_interrupted_approvals_are_settled_at_startup(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    approval = (await client.delete(f"/api/conversations/{conversation}")).json()["approval"]
    await container.approvals.claim(approval["id"], "approved")  # then the process dies
    await container.approvals.col.update_one(
        {"_id": approval["id"]}, {"$set": {"decided_at": utcnow() - timedelta(minutes=5)}}
    )
    await container.startup()
    assert (await container.approvals.get(approval["id"])).status == "failed"


async def test_the_question_lock_outlives_its_ttl_while_held(container: Container) -> None:
    async with container.cache.lock("t", 1, "busy"):
        await asyncio.sleep(1.6)
        assert await container.redis.exists(container.cache.key("lock:t"))
    assert not await container.redis.exists(container.cache.key("lock:t"))
