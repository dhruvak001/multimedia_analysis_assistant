"""Markdown export of one conversation. Reachable only after an approved request."""

from __future__ import annotations

from app.core.errors import ConflictError
from app.db.repositories import (
    ApprovalRepository,
    ConversationRepository,
    MediaRepository,
    MessageRepository,
)
from app.services.media.extractors import clock


class ExportService:
    def __init__(
        self,
        conversations: ConversationRepository,
        messages: MessageRepository,
        media: MediaRepository,
        approvals: ApprovalRepository,
    ) -> None:
        self.conversations, self.messages = conversations, messages
        self.media, self.approvals = media, approvals

    async def markdown(self, approval_id: str) -> tuple[str, str]:
        approval = await self.approvals.get(approval_id)
        if approval.action != "export_conversation" or approval.status != "executed":
            raise ConflictError("This export has not been approved.")
        conversation = await self.conversations.get(approval.conversation_id)
        lines = [f"# {conversation.title}", "", "## Files"]
        for item in await self.media.list(conversation.id):
            length = f", {clock(item.duration)}" if item.duration else ""
            lines.append(f"- {item.filename} ({item.kind.value}{length})")
        lines += ["", "## Conversation"]
        for message in await self.messages.list(conversation.id):
            speaker = "You" if message.role == "user" else "Assistant"
            lines += ["", f"**{speaker}:** {message.content}"]
            for citation in message.citations:
                at = f" at {clock(citation.start)}" if citation.start is not None else ""
                lines.append(f"  [{citation.ref}] {citation.filename}{at}: {citation.snippet}")
        return f"conversation-{conversation.id}.md", "\n".join(lines) + "\n"
