from __future__ import annotations

import httpx
import pytest

from app.container import Container
from app.core.config import Settings
from tests.fakes import scripted_providers
from tests.integration.conftest import new_conversation, upload

pytestmark = pytest.mark.integration


async def test_delete_waits_for_approval_and_rejection_keeps_everything(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "IMG_4821.jpg")

    pending = await client.delete(f"/api/conversations/{conversation}")
    assert pending.status_code == 202
    approval = pending.json()["approval"]
    assert approval["status"] == "pending"
    assert (await client.get(f"/api/conversations/{conversation}")).status_code == 200

    decided = await client.post(
        f"/api/approvals/{approval['id']}/decision", json={"approved": False}
    )
    assert decided.json()["approval"]["status"] == "rejected"
    assert decided.json()["message"]["status"] == "action_cancelled"
    assert (await client.get(f"/api/conversations/{conversation}")).status_code == 200

    twice = await client.post(f"/api/approvals/{approval['id']}/decision", json={"approved": True})
    assert twice.status_code == 409


async def test_approval_survives_a_restart(
    client: httpx.AsyncClient, container: Container, settings: Settings
) -> None:
    conversation = await new_conversation(client)
    media = await upload(client, container, conversation, "IMG_4821.jpg", "IMG_4822.png")
    target = media["IMG_4821.jpg"]["id"]
    approval = (await client.delete(f"/api/media/{target}")).json()["approval"]

    restarted = Container(settings, providers=scripted_providers())
    await restarted.startup()
    try:
        decided, message = await restarted.questions.decide(approval["id"], True)
        assert decided.status == "executed"
        assert message and message.status == "action_completed"
        remaining = await restarted.media.list(conversation)
        assert [m.filename for m in remaining] == ["IMG_4822.png"]
        assert await restarted.segments.for_media(target) == []
    finally:
        await restarted.shutdown()


async def test_history_is_still_there_after_a_restart(
    client: httpx.AsyncClient, container: Container, settings: Settings
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "IMG_4821.jpg")
    await client.post(
        f"/api/conversations/{conversation}/ask", json={"question": "Summarise everything"}
    )

    restarted = Container(settings, providers=scripted_providers())
    await restarted.startup()
    try:
        messages = await restarted.messages.list(conversation)
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[1].citations[0].filename == "IMG_4821.jpg"
        assert messages[1].citations[0].sha256
        assert (await restarted.conversations.get(conversation)).title == "Summarise everything"
    finally:
        await restarted.shutdown()


async def test_chat_request_to_delete_pauses_the_agent(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    reply = (
        await client.post(
            f"/api/conversations/{conversation}/ask",
            json={"question": "Please delete this conversation"},
        )
    ).json()
    assert reply["status"] == "approval_required"
    done = await client.post(
        f"/api/approvals/{reply['approval_id']}/decision", json={"approved": True}
    )
    assert done.json()["approval"]["status"] == "executed"
    assert (await client.get(f"/api/conversations/{conversation}")).status_code == 404


async def test_export_needs_approval_before_download(
    client: httpx.AsyncClient, container: Container
) -> None:
    conversation = await new_conversation(client)
    approval = (await client.post(f"/api/conversations/{conversation}/export")).json()["approval"]
    early = await client.get(f"/api/approvals/{approval['id']}/export")
    assert early.status_code == 409
    await client.post(f"/api/approvals/{approval['id']}/decision", json={"approved": True})
    download = await client.get(f"/api/approvals/{approval['id']}/export")
    assert download.status_code == 200
    assert "## Conversation" in download.text
    assert "attachment" in download.headers["content-disposition"]
