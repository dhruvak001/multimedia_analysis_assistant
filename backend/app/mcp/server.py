"""MCP server exposing the assistant to external clients.

    python -m app.mcp.server            # Streamable HTTP on MCP_HOST:MCP_PORT/mcp
    python -m app.mcp.server --stdio    # for clients that launch a subprocess

Tools call the same services as the web API. Sensitive operations return an
approval request: only a person, in the web app, can approve it. There is
deliberately no tool that lets a client approve its own request.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Annotated, Any, TypeVar

import uvicorn
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

from app.container import Container
from app.core.config import get_settings
from app.core.errors import AppError
from app.models.domain import Approval, Conversation, SegmentKind

T = TypeVar("T")

READ = ToolAnnotations(read_only_hint=True)
DESTRUCTIVE = ToolAnnotations(destructive_hint=True, read_only_hint=False)

Limit = Annotated[int, Field(ge=1, le=20)]


async def _guard(operation: Awaitable[T]) -> T:
    try:
        return await operation
    except AppError as exc:
        raise ToolError(f"{exc.code}: {exc.message}") from exc


def build_server(container: Container, *, manage_lifecycle: bool = True) -> MCPServer:
    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        if manage_lifecycle:
            await container.startup()
        yield

    server = MCPServer(
        "multimedia-assistant",
        instructions=(
            "Ask questions about images, videos and audio already added to a conversation. "
            "Start with list_conversations, then list_media. Answers carry citations with "
            "file names and timestamps. Deleting needs a person's approval in the web app."
        ),
        lifespan=lifespan,
    )

    async def media_scope(conversation_id: str, media_ids: list[str] | None) -> None:
        known = {m.id for m in await container.media.list(conversation_id)}
        if media_ids and set(media_ids) - known:
            raise ToolError("validation_error: unknown media id for this conversation.")

    async def search(
        conversation_id: str,
        query: str,
        media_ids: list[str] | None,
        limit: int,
        kinds: set[SegmentKind] | None,
    ) -> list[dict[str, Any]]:
        conversation = await _guard(container.conversations.get(conversation_id))
        await media_scope(conversation_id, media_ids)
        names = {m.id: m.filename for m in await container.media.list(conversation_id)}
        hits = await _guard(
            container.index.search(
                conversation_id,
                conversation.media_version,
                query,
                media_ids=media_ids,
                kinds=kinds,
                limit=limit,
            )
        )
        return [
            {
                "evidence_id": h.segment.id,
                "media_id": h.segment.media_id,
                "filename": names.get(h.segment.media_id),
                "kind": h.segment.kind.value,
                "start_seconds": h.segment.start,
                "end_seconds": h.segment.end,
                "text": h.segment.text,
                "similarity": round(h.similarity, 4),
            }
            for h in hits
        ]

    def approval_required(approval: Approval) -> dict[str, Any]:
        return {
            "status": "approval_required",
            "approval_id": approval.id,
            "action": approval.summary,
            "how_to_approve": (
                f"A person must approve this in the web app at "
                f"{container.settings.public_web_url}/?c={approval.conversation_id}"
            ),
        }

    @server.tool(annotations=READ)
    async def list_conversations() -> list[dict[str, Any]]:
        """List conversations, most recently used first."""
        items = await container.conversations.list()
        return [
            {"conversation_id": c.id, "title": c.title, "updated_at": c.updated_at.isoformat()}
            for c in items
        ]

    @server.tool()
    async def create_conversation(title: str = "MCP conversation") -> dict[str, str]:
        """Create an empty conversation. Media is added through the web app."""
        item = await container.conversations.create(Conversation(title=title[:120]))
        return {"conversation_id": item.id, "title": item.title}

    @server.tool(annotations=READ)
    async def list_media(conversation_id: str) -> list[dict[str, Any]]:
        """List the files in a conversation with processing status and a summary."""
        await _guard(container.conversations.get(conversation_id))
        return [
            {
                "media_id": m.id,
                "filename": m.filename,
                "kind": m.kind.value,
                "status": m.status.value,
                "duration_seconds": m.duration,
                "summary": m.summary,
                "error": m.error,
            }
            for m in await container.media.list(conversation_id)
        ]

    @server.tool(annotations=READ)
    async def search_media(
        conversation_id: str,
        query: str,
        media_ids: list[str] | None = None,
        limit: Limit = 8,
    ) -> list[dict[str, Any]]:
        """Search everything indexed: image descriptions, video frames and speech."""
        return await search(conversation_id, query, media_ids, limit, None)

    @server.tool(annotations=READ)
    async def search_video_frames(
        conversation_id: str,
        query: str,
        media_ids: list[str] | None = None,
        limit: Limit = 8,
    ) -> list[dict[str, Any]]:
        """Search what is visible in videos. Results carry timestamps."""
        return await search(conversation_id, query, media_ids, limit, {SegmentKind.VIDEO_FRAME})

    @server.tool(annotations=READ)
    async def get_transcript(
        media_id: str, start_seconds: float | None = None, end_seconds: float | None = None
    ) -> dict[str, Any]:
        """Timestamped transcript of an audio or video file, optionally a time window."""
        media = await _guard(container.media.get(media_id))
        segments = await container.segments.for_media(media_id, start_seconds, end_seconds)
        return {
            "media_id": media_id,
            "filename": media.filename,
            "segments": [
                {
                    "evidence_id": s.id,
                    "start_seconds": s.start,
                    "end_seconds": s.end,
                    "speaker": s.speaker,
                    "text": s.text,
                }
                for s in segments
                if s.kind in (SegmentKind.AUDIO_SPEECH, SegmentKind.VIDEO_SPEECH)
            ],
        }

    @server.tool()
    async def ask_question(
        conversation_id: str, question: str, media_ids: list[str] | None = None
    ) -> dict[str, Any]:
        """Ask the agent. Returns a grounded answer with verifiable citations."""
        message = await _guard(container.questions.ask(conversation_id, question, media_ids))
        if message.status == "approval_required" and message.approval_id:
            return approval_required(await container.approvals.get(message.approval_id))
        return {
            "status": message.status,
            "answer": message.content,
            "claims": [b.model_dump() for b in message.blocks],
            "citations": [
                c.model_dump(exclude={"sha256", "thumbnail_id"}) for c in message.citations
            ],
            "clarification_options": message.clarification_options,
        }

    @server.tool(annotations=READ)
    async def get_evidence(evidence_id: str) -> dict[str, Any]:
        """Fetch one cited piece of evidence by id."""
        segment = await _guard(container.segments.get(evidence_id))
        media = await _guard(container.media.get(segment.media_id))
        return {
            "evidence_id": segment.id,
            "media_id": media.id,
            "filename": media.filename,
            "kind": segment.kind.value,
            "start_seconds": segment.start,
            "end_seconds": segment.end,
            "text": segment.text,
        }

    @server.tool(annotations=DESTRUCTIVE)
    async def delete_conversation(conversation_id: str) -> dict[str, Any]:
        """Request deletion of a conversation. Does nothing until a person approves."""
        return approval_required(
            await _guard(
                container.questions.request_action(
                    conversation_id, "delete_conversation", {}, "mcp"
                )
            )
        )

    @server.tool(annotations=DESTRUCTIVE)
    async def delete_media(media_id: str) -> dict[str, Any]:
        """Request removal of one file's data. Does nothing until a person approves."""
        media = await _guard(container.media.get(media_id))
        return approval_required(
            await _guard(
                container.questions.request_action(
                    media.conversation_id, "delete_media", {"media_id": media_id}, "mcp"
                )
            )
        )

    @server.tool(annotations=READ)
    async def get_approval_status(approval_id: str) -> dict[str, Any]:
        """Check whether a person has approved or rejected a request."""
        approval = await _guard(container.approvals.get(approval_id))
        return {"approval_id": approval.id, "status": approval.status, "result": approval.result}

    return server


class BearerAuth:
    """Requires `Authorization: Bearer <MCP_API_KEY>` on the HTTP transport."""

    def __init__(self, app: Any, token: str) -> None:
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                response = JSONResponse({"error": "unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def http_app(server: MCPServer, container: Container) -> Any:
    settings = container.settings
    allowed = [h.strip() for h in settings.mcp_allowed_hosts.split(",") if h.strip()]
    app: Any = server.streamable_http_app(
        host=settings.mcp_host,
        # DNS-rebinding protection: only these Host headers are served.
        transport_security=TransportSecuritySettings(
            allowed_hosts=allowed, allowed_origins=[f"http://{h}" for h in allowed]
        ),
    )
    token = settings.mcp_api_key.get_secret_value() if settings.mcp_api_key else ""
    return BearerAuth(app, token) if token else app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stdio", action="store_true", help="serve over stdin/stdout")
    args = parser.parse_args()
    settings = get_settings()

    async def serve() -> None:
        # One event loop for the clients and the server that use them.
        container = Container(settings)
        if args.stdio:
            await build_server(container).run_stdio_async()
            return
        await container.startup()
        app = http_app(build_server(container, manage_lifecycle=False), container)
        config = uvicorn.Config(
            app, host=settings.mcp_host, port=settings.mcp_port, log_config=None
        )
        await uvicorn.Server(config).serve()

    asyncio.run(serve())


if __name__ == "__main__":
    main()
