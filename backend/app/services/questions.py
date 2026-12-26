"""Asking questions and resolving approvals. Used by both the web API and MCP."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from langgraph.types import Command

from app.agent.graph import STEP_LABELS, AgentGraph
from app.core.config import Limits
from app.core.errors import AppError, ConflictError, ValidationError
from app.db.repositories import (
    ApprovalRepository,
    ConversationRepository,
    MediaRepository,
    MessageRepository,
)
from app.models.domain import Approval, Message
from app.services.cache import Cache
from app.services.llm.base import CallStats, call_stats, wait_listener

log = logging.getLogger(__name__)

StepListener = Callable[[str], Awaitable[None]]

_LOCK_SECONDS = 30  # refreshed while a question runs
_IDEMPOTENCY_SECONDS = 600


class QuestionService:
    def __init__(
        self,
        agent: AgentGraph,
        conversations: ConversationRepository,
        messages: MessageRepository,
        media: MediaRepository,
        approvals: ApprovalRepository,
        cache: Cache,
    ) -> None:
        self.agent, self.cache = agent, cache
        self.conversations, self.messages = conversations, messages
        self.media, self.approvals = media, approvals

    async def ask(
        self,
        conversation_id: str,
        question: str,
        media_ids: list[str] | None = None,
        *,
        request_id: str | None = None,
        on_step: StepListener | None = None,
    ) -> Message:
        question = question.strip()
        if not question:
            raise ValidationError("Type a question first.")
        if len(question) > Limits.QUESTION_CHARS:
            raise ValidationError(f"Questions are limited to {Limits.QUESTION_CHARS} characters.")
        conversation = await self.conversations.get(conversation_id)
        selected = await self._valid_selection(conversation_id, media_ids or [])

        dedupe_key = f"ask:{conversation_id}:{request_id}" if request_id else None
        if dedupe_key and (previous := await self.cache.get_json(dedupe_key)):
            return await self.messages.get(previous)

        async with self.cache.lock(
            f"ask:{conversation_id}",
            _LOCK_SECONDS,
            "A question is already being answered in this conversation.",
        ):
            user = Message(
                conversation_id=conversation_id,
                seq=await self.conversations.next_message_seq(conversation_id),
                role="user",
                content=question,
                media_ids=selected,
            )
            await self.messages.add(user)
            run_id = uuid4().hex
            try:
                reply = await self._run(
                    run_id,
                    {
                        "run_id": run_id,
                        "conversation_id": conversation_id,
                        "question": question,
                        "selected_media": selected,
                        "requested_action": None,
                    },
                    on_step,
                )
            except BaseException:
                await self.messages.delete(user.id)  # a retry should not duplicate it
                raise
            reply.media_ids = selected
            reply.seq = await self.conversations.next_message_seq(conversation_id)
            await self.messages.add(reply)
            if conversation.title == "New conversation":
                title = " ".join(question.split())
                await self.conversations.rename(
                    conversation_id, title[:60] + ("…" if len(title) > 60 else "")
                )
            if dedupe_key:
                await self.cache.set_json(dedupe_key, reply.id, _IDEMPOTENCY_SECONDS)
            return reply

    async def _valid_selection(self, conversation_id: str, media_ids: list[str]) -> list[str]:
        if not media_ids:
            return []
        known = {m.id for m in await self.media.list(conversation_id)}
        if unknown := [i for i in media_ids if i not in known]:
            raise ValidationError("Some selected files are not part of this conversation.",
                                  details={"media_ids": unknown})  # fmt: skip
        return [] if set(media_ids) == known else list(dict.fromkeys(media_ids))

    async def _run(self, run_id: str, payload: Any, on_step: StepListener | None) -> Message:
        """Drives the graph to completion or to an approval pause."""
        config = {"configurable": {"thread_id": run_id}, "recursion_limit": 30}
        stats = CallStats()
        token = call_stats.set(stats)

        async def explain_wait(seconds: int) -> None:
            if on_step:
                await on_step(f"Waiting {seconds} s for Gemini's rate limit")

        listening = wait_listener.set(explain_wait)
        started = time.perf_counter()
        state: dict[str, Any] = {}
        pause: dict[str, Any] | None = None
        finished = False
        try:
            async for mode, chunk in self.agent.graph.astream(
                payload, config, stream_mode=["updates", "values", "debug"]
            ):
                if mode == "values":
                    state = chunk
                elif mode == "debug" and chunk["type"] == "task" and on_step:
                    if label := STEP_LABELS.get(chunk["payload"]["name"]):
                        await on_step(label)
                elif mode == "updates" and "__interrupt__" in chunk:
                    pause = chunk["__interrupt__"][0].value
            finished = True
        finally:
            call_stats.reset(token)
            wait_listener.reset(listening)
            # Failed runs hold the question and file excerpts: do not keep them.
            if not (finished and pause):
                await self.agent.checkpointer.adelete_thread(run_id)
        timings = dict(state.get("timings", {}))
        timings["total"] = int((time.perf_counter() - started) * 1000)
        common: dict[str, Any] = {
            "conversation_id": state["conversation_id"],
            "role": "assistant",
            "timings_ms": timings,
            "model_calls": stats.calls,
            "steps": state.get("steps", []),
        }
        if pause:
            return Message(
                content=f"This needs your approval: {pause['summary']}.",
                status="approval_required",
                approval_id=pause["approval_id"],
                **common,
            )
        log.info(
            "question answered",
            extra={
                "status": state["result"]["status"],
                "model_calls": stats.calls,
                "cached": state.get("cached", False),
                "timings_ms": timings,
            },
        )
        return Message(cached=state.get("cached", False), **state["result"], **common)

    # ── approvals ─────────────────────────────────────────────────────────

    async def request_action(
        self, conversation_id: str, action: str, params: dict, source: str
    ) -> Approval:
        """Start a sensitive operation. It pauses until `decide` is called."""
        await self.conversations.get(conversation_id)
        run_id = uuid4().hex
        reply = await self._run(
            run_id,
            {
                "run_id": run_id,
                "conversation_id": conversation_id,
                "question": action,
                "requested_action": {"action": action, "params": params, "source": source},
            },
            None,
        )
        assert reply.approval_id  # the requested-action path always pauses
        return await self.approvals.get(reply.approval_id)

    async def decide(self, approval_id: str, approved: bool) -> tuple[Approval, Message | None]:
        approval = await self.approvals.claim(approval_id, "approved" if approved else "rejected")
        run_id = approval_id.removeprefix("apr_")
        config = {"configurable": {"thread_id": run_id}}
        snapshot = await asyncio.to_thread(self.agent.graph.get_state, config)
        if not snapshot.next:
            await self.approvals.finish(approval_id, "failed", "The paused run was not found.")
            raise ConflictError("This request has expired. Please start it again.")
        try:
            reply = await self._run(run_id, Command(resume={"approved": approved}), None)
        except BaseException as exc:
            reason = exc.message if isinstance(exc, AppError) else "The action was interrupted."
            await self.approvals.finish(approval_id, "failed", reason)
            raise
        approval = await self.approvals.get(approval_id)
        if approval.action == "delete_conversation" and approval.status == "executed":
            return approval, None
        reply.seq = await self.conversations.next_message_seq(approval.conversation_id)
        reply.approval_id = approval_id
        await self.messages.add(reply)
        return approval, reply
