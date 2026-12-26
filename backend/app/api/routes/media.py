from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, UploadFile

from app.api.deps import ContainerDep, rate_limited
from app.models.domain import Media
from app.schemas.api import ApprovalResponse, MediaList, UploadItem, UploadResponse
from app.services.ingestion import Upload

router = APIRouter(tags=["media"])


@router.post(
    "/conversations/{conversation_id}/media",
    response_model=UploadResponse,
    status_code=202,
    dependencies=[rate_limited("upload")],
)
async def upload(
    conversation_id: str,
    files: Annotated[list[UploadFile], File()],
    container: ContainerDep,
) -> UploadResponse:
    """Accepts files and returns immediately; processing continues in the background."""
    results = await container.ingestion.ingest(
        conversation_id, [Upload(f.filename or "unnamed", f) for f in files]
    )
    return UploadResponse(
        results=[UploadItem.model_validate(r, from_attributes=True) for r in results]
    )


@router.get("/conversations/{conversation_id}/media", response_model=MediaList)
async def list_media(conversation_id: str, container: ContainerDep) -> MediaList:
    await container.conversations.get(conversation_id)
    return MediaList(media=await container.media.list(conversation_id))


@router.get("/media/{media_id}", response_model=Media)
async def media_status(media_id: str, container: ContainerDep) -> Media:
    return await container.media.get(media_id)


@router.delete("/media/{media_id}", response_model=ApprovalResponse, status_code=202)
async def delete_media(media_id: str, container: ContainerDep) -> ApprovalResponse:
    item = await container.media.get(media_id)
    approval = await container.questions.request_action(
        item.conversation_id, "delete_media", {"media_id": media_id}, "web"
    )
    return ApprovalResponse(approval=approval)
