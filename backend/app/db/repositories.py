"""MongoDB persistence. All collection access lives here."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypeVar

from pydantic import BaseModel
from pymongo import ASCENDING, DESCENDING, TEXT, AsyncMongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.errors import ConflictError, NotFoundError
from app.models.domain import (
    Approval,
    Conversation,
    Media,
    MediaStatus,
    Message,
    Segment,
    new_id,
    utcnow,
)

M = TypeVar("M", bound=BaseModel)


def _dump(model: BaseModel) -> dict[str, Any]:
    data = model.model_dump(mode="python")
    data["_id"] = data.pop("id")
    return data


def _load(cls: type[M], doc: dict[str, Any]) -> M:
    data = dict(doc)
    data["id"] = data.pop("_id")
    return cls.model_validate(data)


class Database:
    def __init__(self, url: str, name: str) -> None:
        self.client: AsyncMongoClient = AsyncMongoClient(url, tz_aware=True)
        db = self.client[name]
        self.conversations = db["conversations"]
        self.messages = db["messages"]
        self.media = db["media"]
        self.segments = db["segments"]
        self.thumbnails = db["thumbnails"]
        self.approvals = db["approvals"]

    async def ensure_indexes(self) -> None:
        await self.conversations.create_index([("updated_at", DESCENDING)])
        await self.messages.create_index([("conversation_id", ASCENDING), ("seq", ASCENDING)])
        await self.media.create_index(
            [("conversation_id", ASCENDING), ("sha256", ASCENDING)], unique=True
        )
        await self.media.create_index([("sha256", ASCENDING), ("status", ASCENDING)])
        await self.segments.create_index(
            [("conversation_id", ASCENDING), ("media_id", ASCENDING), ("start", ASCENDING)]
        )
        await self.segments.create_index(
            [("conversation_id", ASCENDING), ("text", TEXT)],
            name="segments_text",
            default_language="english",
        )
        await self.thumbnails.create_index([("media_id", ASCENDING)])
        await self.approvals.create_index([("conversation_id", ASCENDING), ("status", ASCENDING)])

    async def ping(self) -> None:
        await self.client.admin.command("ping")

    async def close(self) -> None:
        await self.client.close()


class ConversationRepository:
    def __init__(self, db: Database) -> None:
        self.col = db.conversations

    async def create(self, conversation: Conversation) -> Conversation:
        await self.col.insert_one(_dump(conversation))
        return conversation

    async def get(self, conversation_id: str) -> Conversation:
        doc = await self.col.find_one({"_id": conversation_id})
        if not doc:
            raise NotFoundError("Conversation not found.")
        return _load(Conversation, doc)

    async def list(self, limit: int = 100) -> list[Conversation]:
        docs = await self.col.find().sort("updated_at", DESCENDING).limit(limit).to_list()
        return [_load(Conversation, d) for d in docs]

    async def rename(self, conversation_id: str, title: str) -> None:
        await self.col.update_one(
            {"_id": conversation_id}, {"$set": {"title": title, "updated_at": utcnow()}}
        )

    async def next_message_seq(self, conversation_id: str) -> int:
        doc = await self.col.find_one_and_update(
            {"_id": conversation_id},
            {"$inc": {"message_seq": 1}, "$set": {"updated_at": utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
        if not doc:
            raise NotFoundError("Conversation not found.")
        return int(doc["message_seq"])

    async def bump_media_version(self, conversation_id: str) -> None:
        await self.col.update_one(
            {"_id": conversation_id},
            {"$inc": {"media_version": 1}, "$set": {"updated_at": utcnow()}},
        )

    async def delete(self, conversation_id: str) -> None:
        await self.col.delete_one({"_id": conversation_id})


class MessageRepository:
    def __init__(self, db: Database) -> None:
        self.col = db.messages

    async def add(self, message: Message) -> Message:
        await self.col.insert_one(_dump(message))
        return message

    async def get(self, message_id: str) -> Message:
        doc = await self.col.find_one({"_id": message_id})
        if not doc:
            raise NotFoundError("Message not found.")
        return _load(Message, doc)

    async def list(self, conversation_id: str, limit: int = 500) -> list[Message]:
        cursor = self.col.find({"conversation_id": conversation_id}).sort("seq", DESCENDING)
        docs = await cursor.limit(limit).to_list()
        return [_load(Message, d) for d in reversed(docs)]

    async def delete(self, message_id: str) -> None:
        await self.col.delete_one({"_id": message_id})

    async def delete_for_conversation(self, conversation_id: str) -> None:
        await self.col.delete_many({"conversation_id": conversation_id})


class MediaRepository:
    def __init__(self, db: Database) -> None:
        self.col = db.media

    async def create(self, media: Media) -> Media:
        try:
            await self.col.insert_one(_dump(media))
        except DuplicateKeyError as exc:
            raise ConflictError("This file is already in the conversation.") from exc
        return media

    async def get(self, media_id: str) -> Media:
        doc = await self.col.find_one({"_id": media_id})
        if not doc:
            raise NotFoundError("Media not found.")
        return _load(Media, doc)

    async def exists(self, media_id: str) -> bool:
        return await self.col.count_documents({"_id": media_id}, limit=1) > 0

    async def find_by_hash(self, conversation_id: str, sha256: str) -> Media | None:
        doc = await self.col.find_one({"conversation_id": conversation_id, "sha256": sha256})
        return _load(Media, doc) if doc else None

    async def find_reusable(self, sha256: str, signature: str, exclude_id: str) -> Media | None:
        doc = await self.col.find_one(
            {
                "sha256": sha256,
                "status": MediaStatus.READY,
                "pipeline_signature": signature,
                "_id": {"$ne": exclude_id},
            }
        )
        return _load(Media, doc) if doc else None

    async def list(self, conversation_id: str) -> list[Media]:
        # Creation order is the alias order (M1, M2...), so it must be stable.
        cursor = self.col.find({"conversation_id": conversation_id}).sort(
            [("created_at", ASCENDING), ("_id", ASCENDING)]
        )
        return [_load(Media, d) for d in await cursor.to_list()]

    async def update(self, media_id: str, **fields: Any) -> None:
        fields["updated_at"] = utcnow()
        await self.col.update_one({"_id": media_id}, {"$set": fields})

    async def delete(self, media_id: str) -> None:
        await self.col.delete_one({"_id": media_id})


class SegmentRepository:
    def __init__(self, db: Database) -> None:
        self.col = db.segments

    async def replace_for_media(self, media_id: str, segments: list[Segment]) -> None:
        """Idempotent: re-running a job never duplicates evidence."""
        await self.col.delete_many({"media_id": media_id})
        if segments:
            docs = []
            for segment in segments:
                doc = _dump(segment)
                doc["embedding"] = segment.embedding
                docs.append(doc)
            await self.col.insert_many(docs)

    @staticmethod
    def _to_segment(doc: dict[str, Any]) -> Segment:
        return _load(Segment, {k: v for k, v in doc.items() if k != "score"})

    async def get(self, segment_id: str) -> Segment:
        doc = await self.col.find_one({"_id": segment_id})
        if not doc:
            raise NotFoundError("Evidence not found. Its media may have been removed.")
        return self._to_segment(doc)

    async def for_conversation(self, conversation_id: str) -> list[Segment]:
        cursor = self.col.find({"conversation_id": conversation_id}).sort(
            [("media_id", ASCENDING), ("start", ASCENDING)]
        )
        return [self._to_segment(d) for d in await cursor.to_list()]

    async def for_media(
        self, media_id: str, start: float | None = None, end: float | None = None
    ) -> list[Segment]:
        query: dict[str, Any] = {"media_id": media_id}
        if end is not None:
            query["start"] = {"$lte": end}
        if start is not None:
            query["end"] = {"$gte": start}
        cursor = self.col.find(query).sort("start", ASCENDING)
        return [self._to_segment(d) for d in await cursor.to_list()]

    async def text_search(self, conversation_id: str, query: str, limit: int) -> list[str]:
        """Keyword ranking via MongoDB's text index. Returns ids, best first."""
        cursor = (
            self.col.find(
                {"conversation_id": conversation_id, "$text": {"$search": query}},
                {"score": {"$meta": "textScore"}},
            )
            .sort([("score", {"$meta": "textScore"})])
            .limit(limit)
        )
        return [d["_id"] for d in await cursor.to_list()]

    async def delete_for_media(self, media_id: str) -> None:
        await self.col.delete_many({"media_id": media_id})

    async def delete_for_conversation(self, conversation_id: str) -> None:
        await self.col.delete_many({"conversation_id": conversation_id})


class ThumbnailRepository:
    """Small derived JPEG previews. Original files are never stored."""

    def __init__(self, db: Database) -> None:
        self.col = db.thumbnails

    async def add(self, conversation_id: str, media_id: str, jpeg: bytes) -> str:
        thumb_id = new_id("thm")
        await self.col.insert_one(
            {
                "_id": thumb_id,
                "conversation_id": conversation_id,
                "media_id": media_id,
                "data": jpeg,
            }
        )
        return thumb_id

    async def find(self, thumb_id: str) -> bytes | None:
        doc = await self.col.find_one({"_id": thumb_id})
        return bytes(doc["data"]) if doc else None

    async def delete_for_media(self, media_id: str) -> None:
        await self.col.delete_many({"media_id": media_id})

    async def delete_for_conversation(self, conversation_id: str) -> None:
        await self.col.delete_many({"conversation_id": conversation_id})


class ApprovalRepository:
    def __init__(self, db: Database) -> None:
        self.col = db.approvals

    async def upsert_pending(self, approval: Approval) -> None:
        """Safe to call twice: an interrupted graph node re-runs from the top."""
        await self.col.update_one(
            {"_id": approval.id}, {"$setOnInsert": _dump(approval)}, upsert=True
        )

    async def get(self, approval_id: str) -> Approval:
        doc = await self.col.find_one({"_id": approval_id})
        if not doc:
            raise NotFoundError("Approval request not found.")
        return _load(Approval, doc)

    async def claim(self, approval_id: str, status: str) -> Approval:
        """Atomically move pending -> approved/rejected so an action runs at most once."""
        doc = await self.col.find_one_and_update(
            {"_id": approval_id, "status": "pending"},
            {"$set": {"status": status, "decided_at": utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
        if not doc:
            existing = await self.get(approval_id)
            raise ConflictError(f"This request was already {existing.status}.")
        return _load(Approval, doc)

    async def finish(self, approval_id: str, status: str, result: str) -> None:
        await self.col.update_one(
            {"_id": approval_id}, {"$set": {"status": status, "result": result}}
        )

    async def delete_others(self, conversation_id: str, keep_id: str) -> None:
        await self.col.delete_many({"conversation_id": conversation_id, "_id": {"$ne": keep_id}})

    async def fail_interrupted(self, decided_before: datetime) -> int:
        """Approved but never finished: the process died while acting on it."""
        result = await self.col.update_many(
            {"status": "approved", "decided_at": {"$lt": decided_before}},
            {"$set": {"status": "failed", "result": "Interrupted. Please request it again."}},
        )
        return result.modified_count

    async def list(self, conversation_id: str, status: str | None = None) -> list[Approval]:
        query: dict[str, Any] = {"conversation_id": conversation_id}
        if status:
            query["status"] = status
        docs = await self.col.find(query).sort("created_at", ASCENDING).to_list()
        return [_load(Approval, d) for d in docs]
