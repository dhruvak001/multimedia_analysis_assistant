from __future__ import annotations

import httpx
import pytest

from app.container import Container
from app.services.llm.contracts import AnswerDraft, Claim, QueryPlan, ToolCall
from tests.fakes import ScriptedChat
from tests.integration.conftest import new_conversation, upload

pytestmark = pytest.mark.integration


def plan(question: str, **kwargs: object) -> QueryPlan:
    kwargs.setdefault("tool_calls", [ToolCall(tool="search_media", query=question)])
    return QueryPlan(standalone_question=question, **kwargs)


async def ask(client: httpx.AsyncClient, conversation: str, question: str, **extra) -> dict:
    response = await client.post(
        f"/api/conversations/{conversation}/ask", json={"question": question, **extra}
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
async def library(client: httpx.AsyncClient, container: Container) -> tuple[str, dict]:
    conversation = await new_conversation(client)
    media = await upload(
        client, container, conversation, "rec_0392.mp3", "clip_0017.mp4", "IMG_4821.jpg"
    )
    return conversation, media


async def test_answer_carries_citations_to_real_evidence(
    client: httpx.AsyncClient, container: Container, chat: ScriptedChat, library
) -> None:
    conversation, media = library
    chat.queue(
        plan("project deadline", tool_calls=[
            ToolCall(tool="search_audio_transcripts", query="project deadline Friday")
        ]),
    )  # fmt: skip

    async def pick_deadline() -> str:
        hits = await container.tools.index.search(
            conversation, 99, "project deadline Friday", limit=10
        )
        assert hits
        return hits[0].segment.text

    assert "deadline" in await pick_deadline()
    answer = await ask(client, conversation, "When is the project deadline mentioned?")

    assert answer["status"] == "partial"  # the mock answerer is deliberately cautious
    assert answer["citations"], answer
    for citation in answer["citations"]:
        segment = await container.segments.get(citation["evidence_id"])
        assert segment.media_id == citation["media_id"]
        assert segment.start == citation["start"]
    assert answer["timings_ms"]["total"] >= answer["timings_ms"]["retrieval"]


async def test_invented_citations_are_rejected_then_removed(
    client: httpx.AsyncClient, chat: ScriptedChat, library
) -> None:
    conversation, _ = library
    invented = AnswerDraft(
        verdict="answered", claims=[Claim(text="A dragon appears.", evidence=["E99"])]
    )
    chat.queue(plan("dragon"), invented, invented, invented, invented)
    answer = await ask(client, conversation, "Is there a dragon?")

    assert answer["status"] == "abstained"
    assert answer["citations"] == []
    assert "dragon" not in answer["content"].lower()
    retries = [
        p for name, p in chat.prompts if name == "AnswerDraft" and "failed verification" in p
    ]
    assert retries, "the model should get one chance to repair its citations"


async def test_abstains_when_evidence_is_insufficient(
    client: httpx.AsyncClient, chat: ScriptedChat, library
) -> None:
    conversation, _ = library
    no = AnswerDraft(verdict="insufficient", missing="No file mentions a helicopter.")
    chat.queue(plan("helicopter"), no, no)
    answer = await ask(client, conversation, "What colour is the helicopter?")
    assert answer["status"] == "abstained"
    assert "helicopter" in answer["content"]
    assert answer["citations"] == []
    assert answer["steps"].count("retrieve") == 2, "it should widen the search once"


async def test_clarifies_then_resolves_the_follow_up(
    client: httpx.AsyncClient, chat: ScriptedChat, library
) -> None:
    conversation, _ = library
    chat.queue(
        plan(
            "What is happening?",
            needs_clarification=True,
            clarification_question="Which file do you mean?",
            clarification_options=["clip_0017.mp4", "rec_0392.mp3"],
        ),
        plan("What happens in clip_0017.mp4?", target_media=["M2"]),
    )
    first = await ask(client, conversation, "What is happening in that one?")
    assert first["status"] == "clarification"
    assert first["clarification_options"] == ["clip_0017.mp4", "rec_0392.mp3"]

    second = await ask(client, conversation, "The video")
    assert {c["filename"] for c in second["citations"]} == {"clip_0017.mp4"}
    planner_prompt = [p for name, p in chat.prompts if name == "QueryPlan"][-1]
    assert "What is happening in that one?" in planner_prompt
    assert "Which file do you mean?" in planner_prompt


async def test_selection_limits_evidence_and_cache_reuses_answers(
    client: httpx.AsyncClient, library
) -> None:
    conversation, media = library
    selected = [media["IMG_4821.jpg"]["id"]]
    first = await ask(client, conversation, "What red things are there?", media_ids=selected)
    assert {c["media_id"] for c in first["citations"]} <= set(selected)

    again = await ask(client, conversation, "What red things are there?", media_ids=selected)
    assert again["cached"] is True
    assert again["model_calls"] == 1, "only the planner should run for a cached answer"


async def test_repeated_request_id_does_not_ask_twice(client: httpx.AsyncClient, library) -> None:
    conversation, _ = library
    first = await ask(client, conversation, "Summarise everything", request_id="abc-1")
    second = await ask(client, conversation, "Summarise everything", request_id="abc-1")
    assert first["id"] == second["id"]
    detail = (await client.get(f"/api/conversations/{conversation}")).json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]


async def test_stream_reports_steps_then_the_result(client: httpx.AsyncClient, library) -> None:
    conversation, _ = library
    response = await client.post(
        f"/api/conversations/{conversation}/ask/stream", json={"question": "Summarise everything"}
    )
    body = response.text
    assert "event: step" in body and "Searching your files" in body
    assert body.index("event: step") < body.index("event: result")


async def test_nothing_to_search_means_no_model_answer(
    client: httpx.AsyncClient, chat: ScriptedChat
) -> None:
    conversation = await new_conversation(client)
    answer = await ask(client, conversation, "What is in the video?")
    assert answer["status"] == "abstained"
    assert not [name for name, _ in chat.prompts if name == "AnswerDraft"]


async def test_that_video_is_asked_about_even_if_the_model_guesses(
    client: httpx.AsyncClient, container: Container, chat: ScriptedChat
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "clip_0017.mp4", "clip_0018.mp4")
    chat.queue(plan("What is happening?", target_media=["M1"]))
    answer = await ask(client, conversation, "What is happening in that video?")
    assert answer["status"] == "clarification"
    assert answer["clarification_options"] == ["clip_0017.mp4", "clip_0018.mp4"]


async def test_internal_aliases_never_reach_the_answer(
    client: httpx.AsyncClient, container: Container, chat: ScriptedChat
) -> None:
    conversation = await new_conversation(client)
    await upload(client, container, conversation, "IMG_4821.jpg")
    chat.queue(
        plan("car"),
        AnswerDraft(verdict="answered", claims=[Claim(text="Image M1 shows it.", evidence=["E1"])]),
    )
    answer = await ask(client, conversation, "What is in the picture?")
    assert answer["content"] == "Image IMG_4821.jpg shows it."
