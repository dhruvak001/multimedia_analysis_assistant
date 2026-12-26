from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ProviderConfigError, ProviderError
from app.services.llm.base import (
    ProviderGate,
    parse_json_as,
    retry_wait,
    structured_with_repair,
    wait_listener,
)
from app.services.llm.contracts import AnswerDraft, QueryPlan


class HttpError(Exception):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


async def test_transient_errors_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("app.services.llm.base.asyncio.sleep", instant)
    attempts = []

    async def flaky() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise HttpError(429)
        return "ok"

    assert await ProviderGate("x", 1, 5, 3).run("test", flaky) == "ok"
    assert len(attempts) == 3


@pytest.mark.parametrize(("status", "expected"), [(401, ProviderConfigError), (422, ProviderError)])
async def test_permanent_errors_fail_at_once(status: int, expected: type) -> None:
    attempts = []

    async def broken() -> str:
        attempts.append(1)
        raise HttpError(status)

    with pytest.raises(expected):
        await ProviderGate("x", 1, 5, 3).run("test", broken)
    assert len(attempts) == 1


def test_json_is_found_inside_fences() -> None:
    parsed = parse_json_as('```json\n{"verdict": "insufficient", "claims": null}\n```', AnswerDraft)
    assert parsed.claims == []


async def test_one_repair_round_then_give_up() -> None:
    replies = iter(["not json", '{"standalone_question": "q"}'])

    async def request(_: str) -> str:
        return next(replies)

    assert (await structured_with_repair(request, "p", QueryPlan)).standalone_question == "q"

    async def hopeless(_: str) -> str:
        return "nope"

    with pytest.raises(ProviderError):
        await structured_with_repair(hopeless, "p", QueryPlan)


def test_mock_provider_is_refused_in_production() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="production", llm_provider="mock")  # type: ignore[call-arg]


def test_retry_waits_as_long_as_the_server_asks() -> None:
    assert retry_wait(429, "... 'retryDelay': '37s' ...", 0) == 38
    assert retry_wait(429, "Please retry in 12.5s.", 0) == 13.5
    assert retry_wait(429, "no hint", 1) == 20
    assert retry_wait(503, "", 2) == 4


async def test_a_rate_limit_wait_is_announced(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("app.services.llm.base.asyncio.sleep", instant)
    heard: list[int] = []

    async def listen(seconds: int) -> None:
        heard.append(seconds)

    calls = iter([HttpError(429), None])

    async def limited() -> str:
        if problem := next(calls):
            raise problem
        return "ok"

    token = wait_listener.set(listen)
    try:
        assert await ProviderGate("x", 1, 5, 2).run("test", limited) == "ok"
    finally:
        wait_listener.reset(token)
    assert heard == [10]
