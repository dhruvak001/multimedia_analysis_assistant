from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ContainerDep
from app.models.domain import Conversation
from app.schemas.api import (
    ApprovalResponse,
    ConversationDetail,
    ConversationList,
    CreateConversation,
    RenameConversation,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.post("", response_model=Conversation, status_code=201)
async def create(body: CreateConversation, container: ContainerDep) -> Conversation:
    title = (body.title or "").strip()
    return await container.conversations.create(
        Conversation(title=title) if title else Conversation()
    )


@router.get("", response_model=ConversationList)
async def list_all(container: ContainerDep) -> ConversationList:
    return ConversationList(conversations=await container.conversations.list())


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def detail(conversation_id: str, container: ContainerDep) -> ConversationDetail:
    conversation = await container.conversations.get(conversation_id)
    return ConversationDetail(
        conversation=conversation,
        messages=await container.messages.list(conversation_id),
        media=await container.media.list(conversation_id),
        approvals=await container.approvals.list(conversation_id),
    )


@router.patch("/{conversation_id}", response_model=Conversation)
async def rename(
    conversation_id: str, body: RenameConversation, container: ContainerDep
) -> Conversation:
    await container.conversations.get(conversation_id)
    await container.conversations.rename(conversation_id, body.title.strip())
    return await container.conversations.get(conversation_id)


@router.delete("/{conversation_id}", response_model=ApprovalResponse, status_code=202)
async def delete(conversation_id: str, container: ContainerDep) -> ApprovalResponse:
    """Destructive: returns an approval request. Nothing changes until it is approved."""
    approval = await container.questions.request_action(
        conversation_id, "delete_conversation", {}, "web"
    )
    return ApprovalResponse(approval=approval)


@router.post("/{conversation_id}/export", response_model=ApprovalResponse, status_code=202)
async def export(conversation_id: str, container: ContainerDep) -> ApprovalResponse:
    approval = await container.questions.request_action(
        conversation_id, "export_conversation", {}, "web"
    )
    return ApprovalResponse(approval=approval)
