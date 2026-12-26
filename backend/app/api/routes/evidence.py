from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import Response

from app.api.deps import ContainerDep
from app.core.errors import NotFoundError
from app.schemas.api import EvidenceResponse

router = APIRouter(tags=["evidence"])

_NEIGHBOUR_SECONDS = 15.0


@router.get("/evidence/{segment_id}", response_model=EvidenceResponse)
async def evidence(segment_id: str, container: ContainerDep) -> EvidenceResponse:
    segment = await container.segments.get(segment_id)
    media = await container.media.get(segment.media_id)
    context = []
    if segment.start is not None:
        context = [
            s
            for s in await container.segments.for_media(
                media.id,
                max(0.0, segment.start - _NEIGHBOUR_SECONDS),
                (segment.end or segment.start) + _NEIGHBOUR_SECONDS,
            )
            if s.id != segment.id
        ][:12]
    return EvidenceResponse(
        segment=segment,
        filename=media.filename,
        media_kind=media.kind.value,
        sha256=media.sha256,
        context=context,
    )


@router.get("/thumbnails/{thumbnail_id}")
async def thumbnail(thumbnail_id: str, container: ContainerDep) -> Response:
    preview = await container.thumbnails.find(thumbnail_id)
    if preview is None:
        raise NotFoundError("Preview not found.")
    return Response(
        preview,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )
