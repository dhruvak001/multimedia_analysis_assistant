"""Operations that need a person's approval. Only the approval flow calls `execute`."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from app.core.errors import NotFoundError, ValidationError
from app.db.repositories import (
    ApprovalRepository,
    ConversationRepository,
    MediaRepository,
    MessageRepository,
    SegmentRepository,
    ThumbnailRepository,
)
from app.models.domain import Approval
from app.services.cache import Cache
from app.services.media.staging import Staging


async def describe_action(
    action: dict[str, Any], conversation_id: str, media: MediaRepository
) -> str:
    name = action["action"]
    if name == "delete_media":
        item = await media.get(action.get("params", {}).get("media_id", ""))
        if item.conversation_id != conversation_id:
            raise NotFoundError("Media not found.")
        return f"Remove '{item.filename}' and everything extracted from it"
    if name == "delete_conversation":
        return "Delete this conversation, its messages and all extracted media data"
    if name == "export_conversation":
        return "Export this conversation, including transcript excerpts, to a downloadable file"
    raise ValidationError(f"Unknown action '{name}'.")


class ActionExecutor:
    def __init__(
        self,
        conversations: ConversationRepository,
        messages: MessageRepository,
        media: MediaRepository,
        segments: SegmentRepository,
        thumbnails: ThumbnailRepository,
        approvals: ApprovalRepository,
        staging: Staging,
        checkpointer: BaseCheckpointSaver,
        cache: Cache,
    ) -> None:
        self.conversations, self.messages, self.media = conversations, messages, media
        self.segments, self.thumbnails = segments, thumbnails
        self.approvals, self.staging = approvals, staging
        self.checkpointer, self.cache = checkpointer, cache

    async def execute(self, approval: Approval) -> str:
        try:
            outcome = await self._execute(approval)
        except Exception:
            await self.approvals.finish(approval.id, "failed", "The action failed.")
            raise
        await self.approvals.finish(approval.id, "executed", outcome)
        return outcome

    async def _execute(self, approval: Approval) -> str:
        conversation_id = approval.conversation_id
        if approval.action == "delete_media":
            media_id = approval.params["media_id"]
            item = await self.media.get(media_id)
            await self.media.delete(media_id)
            await self.segments.delete_for_media(media_id)
            await self.thumbnails.delete_for_media(media_id)
            self.staging.remove(media_id)
            await self.conversations.bump_media_version(conversation_id)
            return f"Removed '{item.filename}' and its extracted data."
        if approval.action == "delete_conversation":
            for item in await self.media.list(conversation_id):
                await self.media.delete(item.id)
                self.staging.remove(item.id)
            await self.segments.delete_for_conversation(conversation_id)
            await self.thumbnails.delete_for_conversation(conversation_id)
            await self.messages.delete_for_conversation(conversation_id)
            # Paused agent runs hold questions and excerpts of the files.
            for other in await self.approvals.list(conversation_id):
                if other.id != approval.id:
                    await self.checkpointer.adelete_thread(other.id.removeprefix("apr_"))
            await self.approvals.delete_others(conversation_id, approval.id)
            await self.cache.delete_prefix(f"answer:{conversation_id}:")
            await self.conversations.delete(conversation_id)
            return "Conversation deleted."
        return "Export approved. Your download is ready."
