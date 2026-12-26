from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.deps import ContainerDep, rate_limited
from app.core.errors import AppError
from app.models.domain import Message
from app.schemas.api import AskRequest

log = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["questions"])

# Strong references: a question keeps running (and is saved) if the browser disconnects.
_running: set[asyncio.Task] = set()


@router.post("/{conversation_id}/ask", response_model=Message, dependencies=[rate_limited("ask")])
async def ask(conversation_id: str, body: AskRequest, container: ContainerDep) -> Message:
    return await container.questions.ask(
        conversation_id, body.question, body.media_ids, request_id=body.request_id
    )


def _event(name: str, data: str) -> str:
    return f"event: {name}\ndata: {data}\n\n"


@router.post("/{conversation_id}/ask/stream", dependencies=[rate_limited("ask")])
async def ask_stream(
    conversation_id: str, body: AskRequest, container: ContainerDep
) -> StreamingResponse:
    """Server-sent events: `step` while the agent works, then `result` or `error`.

    Claims are only sent after their citations have been verified, so the answer
    arrives whole rather than token by token.
    """
    events: asyncio.Queue[str | None] = asyncio.Queue()

    async def on_step(label: str) -> None:
        await events.put(_event("step", json.dumps({"label": label})))

    async def work() -> None:
        try:
            message = await container.questions.ask(
                conversation_id,
                body.question,
                body.media_ids,
                request_id=body.request_id,
                on_step=on_step,
            )
            await events.put(_event("result", message.model_dump_json()))
        except AppError as exc:
            await events.put(
                _event("error", json.dumps({"code": exc.code, "message": exc.message}))
            )
        except Exception:
            log.exception("question failed")
            await events.put(
                _event(
                    "error",
                    json.dumps({"code": "internal_error", "message": "Something went wrong."}),
                )
            )
        finally:
            await events.put(None)

    task = asyncio.create_task(work())
    _running.add(task)
    task.add_done_callback(_running.discard)

    async def stream() -> AsyncIterator[str]:
        while True:
            try:
                item = await asyncio.wait_for(events.get(), 15)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if item is None:
                return
            yield item

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
