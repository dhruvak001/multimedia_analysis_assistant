from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import Response

from app.api.deps import ContainerDep
from app.models.domain import Approval
from app.schemas.api import ApprovalList, ApprovalResponse, Decision

router = APIRouter(tags=["approvals"])


@router.get("/conversations/{conversation_id}/approvals", response_model=ApprovalList)
async def list_approvals(
    conversation_id: str, container: ContainerDep, status: str | None = None
) -> ApprovalList:
    return ApprovalList(approvals=await container.approvals.list(conversation_id, status))


@router.get("/approvals/{approval_id}", response_model=Approval)
async def get_approval(approval_id: str, container: ContainerDep) -> Approval:
    return await container.approvals.get(approval_id)


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalResponse)
async def decide(approval_id: str, body: Decision, container: ContainerDep) -> ApprovalResponse:
    """Resumes the paused agent run with the person's answer."""
    approval, message = await container.questions.decide(approval_id, body.approved)
    return ApprovalResponse(approval=approval, message=message)


@router.get("/approvals/{approval_id}/export")
async def download_export(approval_id: str, container: ContainerDep) -> Response:
    filename, text = await container.exports.markdown(approval_id)
    return Response(
        text,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
