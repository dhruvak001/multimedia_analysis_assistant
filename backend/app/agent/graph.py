"""The LangGraph agent.

load_context ─┬─> request_approval ──(interrupt)──> execute_action ──> END
              └─> understand ─┬─> request_approval
                              ├─> clarify / greet / abstain ──> END
                              └─> check_cache ─┬─> finalize (hit)
                                               └─> retrieve <──────────┐
                                                    │ assess           │ widen once
                                                    ├─> abstain        │
                                                    └─> generate <─┐   │
                                                         validate ─┴───┘
                                                            └─> finalize ──> END
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agent.citations import CheckedClaim, build_citations, check_draft
from app.agent.state import AgentState, CatalogEntry, EvidenceItem
from app.agent.tools import MediaTools, ToolContext
from app.core.config import Limits, Settings
from app.db.repositories import (
    ApprovalRepository,
    ConversationRepository,
    MediaRepository,
    MessageRepository,
)
from app.models.domain import Approval, MediaStatus, Message
from app.services.actions import ActionExecutor, describe_action
from app.services.cache import Cache
from app.services.llm import prompts
from app.services.llm.contracts import AnswerDraft, QueryPlan, ToolCall
from app.services.llm.factory import Providers
from app.services.media.extractors import clock

MAX_EVIDENCE = 24
MAX_GENERATIONS = 2
MAX_RETRIEVALS = 2
_ACTION_INTENTS = {"delete_media", "delete_conversation", "export_conversation"}

_VAGUE = re.compile(
    r"\b(?:that|this)\s+(video|clip|image|picture|photo|recording|audio|file)\b"
    r"(?!\s+(?:where|that|which|with|of|showing|about))",
    re.IGNORECASE,
)
_NOUN_KINDS = {
    "video": {"video"}, "clip": {"video"}, "image": {"image"}, "picture": {"image"},
    "photo": {"image"}, "audio": {"audio"}, "recording": {"audio", "video"},
    "file": {"image", "video", "audio"},
}  # fmt: skip

# Shown to the user while the graph runs.
STEP_LABELS = {
    "load_context": "Reading the conversation",
    "understand": "Understanding the question",
    "check_cache": "Checking earlier answers",
    "retrieve": "Searching your files",
    "generate": "Writing the answer",
    "validate": "Verifying citations",
    "request_approval": "Asking for your approval",
    "execute_action": "Carrying out the action",
}


def _history_line(message: Message, aliases: dict[str, str]) -> str:
    if message.role == "user":
        return f"USER: {message.content[:500]}"
    cited = []
    for c in message.citations[:6]:
        where = aliases.get(c.media_id, "removed file")
        if c.start is not None:
            where += f" {c.start:.0f}s-{(c.end or c.start):.0f}s"
        cited.append(where)
    note = f" [cited: {', '.join(cited)}]" if cited else ""
    options = (
        f" [offered choices: {'; '.join(message.clarification_options)}]"
        if message.clarification_options
        else ""
    )
    return f"ASSISTANT ({message.status}): {message.content[:600]}{note}{options}"


def _name_files(text: str, catalog: list[CatalogEntry], source: str = "") -> str:
    """Replace internal aliases (M1, M2) with file names, unless the media itself says them."""
    names = {e.alias: e.filename for e in catalog}

    def swap(match: re.Match[str]) -> str:
        alias = match.group(0)
        return alias if alias in source else names.get(alias, alias)

    return re.sub(r"\bM\d{1,2}\b", swap, text)


def _vague_reference(question: str, catalog: list[CatalogEntry]) -> list[CatalogEntry]:
    """The files "that video" could mean, when the wording alone cannot choose."""
    match = _VAGUE.search(question)
    if not match:
        return []
    kinds = _NOUN_KINDS[match.group(1).lower()]
    candidates = [e for e in catalog if e.kind in kinds]
    return candidates if len(candidates) > 1 else []


def _catalog_lines(catalog: list[CatalogEntry]) -> str:
    lines = []
    for e in catalog:
        length = f" | {clock(e.duration)}" if e.duration else ""
        lines.append(
            f'{e.alias} | {e.kind} | "{e.filename}"{length} | {e.status} | {e.summary[:220]}'
        )
    return "\n".join(lines) or "(no files)"


class AgentGraph:
    def __init__(
        self,
        settings: Settings,
        providers: Providers,
        tools: MediaTools,
        conversations: ConversationRepository,
        messages: MessageRepository,
        media: MediaRepository,
        approvals: ApprovalRepository,
        actions: ActionExecutor,
        cache: Cache,
        checkpointer: BaseCheckpointSaver,
    ) -> None:
        self.settings, self.providers, self.tools = settings, providers, tools
        self.conversations, self.messages, self.media = conversations, messages, media
        self.approvals, self.actions, self.cache = approvals, actions, cache
        self.checkpointer = checkpointer
        self.graph = self._compile()

    # ── wiring ────────────────────────────────────────────────────────────

    def _compile(self) -> Any:
        builder = StateGraph(AgentState)
        nodes: dict[str, Callable[[AgentState], Awaitable[dict]]] = {
            "load_context": self.load_context,
            "understand": self.understand,
            "clarify": self.clarify,
            "greet": self.greet,
            "abstain": self.abstain,
            "check_cache": self.check_cache,
            "retrieve": self.retrieve,
            "generate": self.generate,
            "validate": self.validate,
            "finalize": self.finalize,
            "request_approval": self.request_approval,
            "execute_action": self.execute_action,
        }
        for name, node in nodes.items():
            builder.add_node(name, self._timed(name, node))  # type: ignore[call-overload]
        builder.add_edge(START, "load_context")
        builder.add_conditional_edges(
            "load_context", self.route_entry, ["request_approval", "understand"]
        )
        builder.add_conditional_edges(
            "understand",
            self.route_plan,
            ["request_approval", "clarify", "greet", "abstain", "check_cache"],
        )
        builder.add_conditional_edges("check_cache", self.route_cache, ["finalize", "retrieve"])
        builder.add_conditional_edges(
            "retrieve", self.assess_evidence, ["generate", "retrieve", "abstain", "finalize"]
        )
        builder.add_edge("generate", "validate")
        builder.add_conditional_edges(
            "validate", self.route_validation, ["generate", "retrieve", "finalize"]
        )
        builder.add_edge("request_approval", "execute_action")
        for terminal in ("clarify", "greet", "abstain", "finalize", "execute_action"):
            builder.add_edge(terminal, END)
        return builder.compile(checkpointer=self.checkpointer)

    @staticmethod
    def _timed(
        name: str, node: Callable[[AgentState], Awaitable[dict]]
    ) -> Callable[[AgentState], Awaitable[dict]]:
        bucket = {
            "understand": "understand",
            "retrieve": "retrieval",
            "generate": "generation",
            "validate": "validation",
        }.get(name)

        @functools.wraps(node)
        async def run(state: AgentState) -> dict:
            started = time.perf_counter()
            update = await node(state)
            elapsed = int((time.perf_counter() - started) * 1000)
            return update | {
                "steps": [name],
                "timings": {bucket: elapsed} if bucket else {},
            }

        return run

    # ── nodes ─────────────────────────────────────────────────────────────

    async def load_context(self, state: AgentState) -> dict:
        conversation_id = state["conversation_id"]
        conversation, media, messages = await asyncio.gather(
            self.conversations.get(conversation_id),
            self.media.list(conversation_id),
            self.messages.list(conversation_id, limit=Limits.HISTORY_MESSAGES + 1),
        )
        catalog = [
            CatalogEntry(
                alias=f"M{i}",
                media_id=m.id,
                filename=m.filename,
                sha256=m.sha256,
                kind=m.kind.value,
                status=m.status.value,
                duration=m.duration,
                summary=m.summary,
                thumbnail_id=m.thumbnail_id,
            )
            for i, m in enumerate(media, start=1)
        ]
        aliases = {e.media_id: e.alias for e in catalog}
        # The newest user message is the question itself.
        if messages and messages[-1].role == "user":
            messages = messages[:-1]
        history = [_history_line(m, aliases) for m in messages[-Limits.HISTORY_MESSAGES :]]
        return {
            "media_version": conversation.media_version,
            "catalog": [e.model_dump() for e in catalog],
            "history": history,
        }

    async def understand(self, state: AgentState) -> dict:
        catalog = self._catalog(state)
        selected = [e.alias for e in catalog if e.media_id in state.get("selected_media", [])]
        selection = f"The user has selected only: {', '.join(selected)}.\n" if selected else ""
        history = "\n".join(state.get("history", [])) or "(none)"
        plan = await self.providers.chat.structured(
            system=prompts.PLANNER_SYSTEM,
            prompt=(
                f"FILES:\n{_catalog_lines(catalog)}\n\nHISTORY:\n{history}\n\n{selection}"
                f"QUESTION: {state['question']}"
            ),
            schema=QueryPlan,
        )
        plan = self._repair_plan(plan, catalog, selected)
        fresh = not state.get("history") and not selected
        if fresh and (candidates := _vague_reference(state["question"], catalog)):
            plan.needs_clarification = True
            plan.clarification_question = "Which one do you mean?"
            plan.clarification_options = [e.filename for e in candidates]
        return {"plan": plan.model_dump()}

    def _repair_plan(
        self, plan: QueryPlan, catalog: list[CatalogEntry], selected: list[str]
    ) -> QueryPlan:
        """Enforce invariants the model is asked for but not trusted to keep."""
        known = {e.alias for e in catalog}
        plan.target_media = [a for a in plan.target_media if a in known]
        if selected:
            plan.target_media = [a for a in plan.target_media if a in selected] or selected
        for call in plan.tool_calls:
            call.media = [a for a in call.media if a in known] or list(plan.target_media)
        plan.tool_calls = plan.tool_calls[:4]
        candidates = len(selected or known)
        if plan.needs_clarification and (candidates < 2 or not plan.clarification_question):
            plan.needs_clarification = False
        if plan.intent == "delete_media" and len(plan.target_media) != 1:
            plan.needs_clarification = True
            plan.clarification_question = "Which file should I remove?"
            plan.clarification_options = [f"Remove {e.filename}" for e in catalog]
        if not plan.standalone_question.strip():
            plan.standalone_question = "Describe the files."
        used = {call.tool for call in plan.tool_calls}
        default_calls = []
        if plan.intent in ("overview", "compare") and "get_media_overview" not in used:
            default_calls.append(ToolCall(tool="get_media_overview", media=plan.target_media))
        if plan.intent == "metadata" and "get_media_metadata" not in used:
            default_calls.append(ToolCall(tool="get_media_metadata", media=plan.target_media))
        if not plan.tool_calls and not default_calls:
            default_calls.append(
                ToolCall(
                    tool="search_media", query=plan.standalone_question, media=plan.target_media
                )
            )
        plan.tool_calls += default_calls
        return plan

    async def clarify(self, state: AgentState) -> dict:
        plan = QueryPlan.model_validate(state["plan"])
        catalog = self._catalog(state)
        options = plan.clarification_options or [e.filename for e in catalog]
        return {
            "result": {
                "status": "clarification",
                "content": _name_files(
                    plan.clarification_question or "Which file do you mean?", catalog
                ),
                "clarification_options": [_name_files(o, catalog) for o in options[:6]],
            }
        }

    async def greet(self, state: AgentState) -> dict:
        ready = sum(e.status == MediaStatus.READY for e in self._catalog(state))
        files = f"{ready} file{'s are' if ready != 1 else ' is'} ready" if ready else "no files yet"
        return {
            "result": {
                "status": "info",
                "content": (
                    "I answer questions about the images, videos and audio you add, and show "
                    f"the exact frame or timestamp behind each answer. You have {files}."
                ),
            }
        }

    async def abstain(self, state: AgentState) -> dict:
        catalog = self._catalog(state)
        busy = [e for e in catalog if e.status in (MediaStatus.QUEUED, MediaStatus.PROCESSING)]
        if not catalog:
            reason = "Add some images, videos or audio files first, then ask about them."
        elif not any(e.status == MediaStatus.READY for e in catalog):
            reason = (
                "Your files are still being processed. Ask again when they show Ready."
                if busy
                else "None of the files could be processed, so there is nothing to search."
            )
        else:
            reason = "I couldn't determine that from these files: no relevant evidence was found."
        return {"result": {"status": "abstained", "content": reason}}

    async def check_cache(self, state: AgentState) -> dict:
        plan = state["plan"]
        material = json.dumps(
            [
                state["conversation_id"],
                state["media_version"],
                plan["intent"],
                plan["standalone_question"].strip().lower(),
                sorted(plan["target_media"]),
                sorted(state.get("selected_media", [])),
                self.providers.chat.name,
                self.providers.embedder.name,
            ]
        )
        digest = hashlib.sha256(material.encode()).hexdigest()
        key = f"answer:{state['conversation_id']}:{digest}"
        hit = await self.cache.get_json(key)
        if hit:
            return {"cache_key": key, "cached": True, "result": hit}
        return {"cache_key": key, "cached": False, "retrieval_round": 0, "generation_attempts": 0}

    async def retrieve(self, state: AgentState) -> dict:
        plan = QueryPlan.model_validate(state["plan"])
        catalog = self._catalog(state)
        ready = [e for e in catalog if e.status == MediaStatus.READY]
        attempt = state.get("retrieval_round", 0) + 1
        context = ToolContext(
            conversation_id=state["conversation_id"],
            media_version=state["media_version"],
            catalog=ready,
            question=plan.standalone_question,
            scope=list(state.get("selected_media", [])),
            top_k=self.settings.retrieval_top_k,
        )
        if attempt == 1:
            calls = plan.tool_calls
        else:  # widen: any type, plus even coverage of the files in question
            calls = [
                ToolCall(tool="search_media", query=state["question"], media=plan.target_media),
                ToolCall(tool="get_media_overview", media=plan.target_media),
            ]
        results = await asyncio.gather(*(self.tools.run(call, context) for call in calls))

        merged: dict[str, EvidenceItem] = {}
        for item in (EvidenceItem.model_validate(e) for e in state.get("evidence", [])):
            merged[item.segment_id] = item
        # Interleave tools so one large result set cannot push the others out.
        queues = [list(r.items) for r in results]
        while any(queues) and len(merged) < MAX_EVIDENCE:
            for queue in queues:
                if queue and len(merged) < MAX_EVIDENCE:
                    item = queue.pop(0)
                    merged.setdefault(item.segment_id, item)
        order = {e.media_id: i for i, e in enumerate(catalog)}
        evidence = sorted(merged.values(), key=lambda i: (order.get(i.media_id, 0), i.start or 0))
        for number, item in enumerate(evidence, start=1):
            item.eid = f"E{number}"
        return {
            "evidence": [e.model_dump() for e in evidence],
            "retrieval_round": attempt,
            "found_more": len(evidence) > len(state.get("evidence", [])),
        }

    async def generate(self, state: AgentState) -> dict:
        plan = state["plan"]
        catalog = self._catalog(state)
        aliases = {e.media_id: e.alias for e in catalog}
        evidence = "\n".join(
            f'[{e["eid"]}] {aliases.get(e["media_id"], "?")} "{e["filename"]}" | {e["label"]}\n'
            f"{e['text']}"
            for e in state["evidence"]
        )
        history = "\n".join(state.get("history", [])[-4:]) or "(none)"
        unready = [f'"{e.filename}" ({e.status})' for e in catalog if e.status != MediaStatus.READY]
        note = f"\nNot searchable: {', '.join(unready)}." if unready else ""
        feedback = (
            f"\n\nYour previous draft failed verification:\n{state['feedback']}\nFix it."
            if state.get("feedback")
            else ""
        )
        draft = await self.providers.chat.structured(
            system=prompts.ANSWER_SYSTEM,
            prompt=(
                f"FILES:\n{_catalog_lines(catalog)}{note}\n\nRECENT CONVERSATION:\n{history}\n\n"
                f"EVIDENCE:\n{evidence}\n\nQUESTION: {plan['standalone_question']}\n"
                f"(as asked: {state['question']}){feedback}"
            ),
            schema=AnswerDraft,
        )
        return {
            "draft": draft.model_dump(),
            "generation_attempts": state.get("generation_attempts", 0) + 1,
        }

    async def validate(self, state: AgentState) -> dict:
        draft = AnswerDraft.model_validate(state["draft"])
        evidence = [EvidenceItem.model_validate(e) for e in state["evidence"]]
        check = check_draft(draft, evidence)
        return {
            "checked": {
                "claims": [{"text": c.text, "evidence": c.evidence} for c in check.claims],
                "problems": check.problems,
            },
            "feedback": "\n".join(check.problems),
        }

    async def finalize(self, state: AgentState) -> dict:
        if state.get("cached"):
            return {}
        draft = AnswerDraft.model_validate(state["draft"])
        evidence = [EvidenceItem.model_validate(e) for e in state["evidence"]]
        claims = [CheckedClaim(**c) for c in state["checked"]["claims"]]
        removed = bool(state["checked"]["problems"])
        catalog = self._catalog(state)
        source = " ".join(e.text for e in evidence)
        for claim in claims:
            claim.text = _name_files(claim.text, catalog, source)
        if draft.missing:
            draft.missing = _name_files(draft.missing, catalog, source)
        if draft.verdict == "insufficient" or not claims:
            reason = draft.missing or "The files do not contain enough information."
            if not claims and removed:
                reason = "I could not produce an answer whose citations check out."
            return {
                "result": {
                    "status": "abstained",
                    "content": f"I couldn't determine that from these files. {reason}",
                }
            }
        blocks, citations = build_citations(claims, evidence)
        status = "partial" if draft.verdict == "partial" or removed else "answered"
        notes = []
        if draft.verdict == "partial" and draft.missing:
            notes.append(f"Not determined: {draft.missing}")
        if removed:
            notes.append("Some statements were removed because their evidence did not check out.")
        blocks_data = [b.model_dump() for b in blocks]
        blocks_data += [{"text": n, "refs": []} for n in notes]
        result = {
            "status": status,
            "content": " ".join(b["text"] for b in blocks_data),
            "blocks": blocks_data,
            "citations": [c.model_dump() for c in citations],
        }
        if not removed:
            await self.cache.set_json(
                state["cache_key"], result, self.settings.answer_cache_ttl_seconds
            )
        return {"result": result}

    async def request_approval(self, state: AgentState) -> dict:
        """Persist the request, then pause. On resume this node runs again from the top."""
        action = state.get("requested_action") or self._action_from_plan(state)
        approval = Approval(
            id=f"apr_{state['run_id']}",
            conversation_id=state["conversation_id"],
            action=action["action"],
            params=action.get("params", {}),
            summary=await describe_action(action, state["conversation_id"], self.media),
            source=action.get("source", "chat"),
        )
        await self.approvals.upsert_pending(approval)
        decision = interrupt(
            {"approval_id": approval.id, "action": approval.action, "summary": approval.summary}
        )
        return {"approval_id": approval.id, "approved": bool(decision.get("approved"))}

    async def execute_action(self, state: AgentState) -> dict:
        approval = await self.approvals.get(state["approval_id"])
        if not state.get("approved"):
            return {
                "result": {
                    "status": "action_cancelled",
                    "content": f"Cancelled, nothing changed. Declined: {approval.summary}.",
                }
            }
        outcome = await self.actions.execute(approval)
        return {"result": {"status": "action_completed", "content": outcome}}

    # ── routing ───────────────────────────────────────────────────────────

    def route_entry(self, state: AgentState) -> str:
        return "request_approval" if state.get("requested_action") else "understand"

    def route_plan(self, state: AgentState) -> str:
        plan = state["plan"]
        if plan["needs_clarification"]:
            return "clarify"
        if plan["intent"] in _ACTION_INTENTS:
            return "request_approval"
        if plan["intent"] == "chitchat":
            return "greet"
        if not any(e["status"] == MediaStatus.READY for e in state["catalog"]):
            return "abstain"
        return "check_cache"

    def route_cache(self, state: AgentState) -> str:
        return "finalize" if state.get("cached") else "retrieve"

    def assess_evidence(self, state: AgentState) -> str:
        if state["retrieval_round"] > 1 and not state["found_more"] and state.get("draft"):
            return "finalize"  # same evidence: do not pay for the same answer twice
        if state.get("evidence"):
            return "generate"
        return "retrieve" if state["retrieval_round"] < MAX_RETRIEVALS else "abstain"

    def route_validation(self, state: AgentState) -> str:
        if state["checked"]["problems"] and state["generation_attempts"] < MAX_GENERATIONS:
            return "generate"
        # A wider search is worth one more pass only if the first one was narrow.
        narrow = state["plan"]["intent"] not in ("overview", "compare", "metadata")
        insufficient = state["draft"]["verdict"] == "insufficient"
        if insufficient and narrow and state["retrieval_round"] < MAX_RETRIEVALS:
            return "retrieve"
        return "finalize"

    # ── helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _catalog(state: AgentState) -> list[CatalogEntry]:
        return [CatalogEntry.model_validate(e) for e in state["catalog"]]

    def _action_from_plan(self, state: AgentState) -> dict:
        plan = state["plan"]
        params: dict[str, str] = {}
        if plan["intent"] == "delete_media":
            alias = plan["target_media"][0]
            params["media_id"] = next(e.media_id for e in self._catalog(state) if e.alias == alias)
        return {"action": plan["intent"], "params": params, "source": "chat"}
