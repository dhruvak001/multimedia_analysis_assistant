from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import ContainerDep
from app.core.config import Limits
from app.schemas.api import ConfigResponse, HealthResponse
from app.services.media.validation import FORMATS

router = APIRouter(tags=["system"])

_PRIVACY_GEMINI = (
    "Your original files are never stored. While processing, images, video frames and audio "
    "are sent to Google Gemini. On Google's free tier, what you send may be used to improve "
    "Google products and may be read by human reviewers, so do not add private material."
)
_PRIVACY_MOCK = "Demo mode: nothing is sent to any AI provider and nothing is really analysed."


@router.get("/health", response_model=HealthResponse)
async def health(container: ContainerDep) -> HealthResponse:
    report = await container.health()
    return HealthResponse(problems=container.provider_problems(), **report)


@router.get("/config", response_model=ConfigResponse)
async def config(container: ContainerDep) -> ConfigResponse:
    settings = container.settings
    mock = settings.llm_provider == "mock"
    notice = _PRIVACY_MOCK if mock else _PRIVACY_GEMINI
    if settings.store_thumbnails:
        notice += " Small previews and extracted text are kept so answers can be checked."
    formats: dict[str, list[str]] = {}
    for ext, fmt in FORMATS.items():
        formats.setdefault(fmt.kind.value, []).append(ext)
    return ConfigResponse(
        provider=settings.llm_provider,
        models=settings.models,
        mock=mock,
        privacy_notice=notice,
        limits={
            "max_upload_mb": settings.max_upload_mb,
            "max_files_per_upload": settings.max_files_per_upload,
            "max_video_seconds": settings.max_video_seconds,
            "max_audio_seconds": settings.max_audio_seconds,
            "question_chars": Limits.QUESTION_CHARS,
        },
        formats=formats,
        store_thumbnails=settings.store_thumbnails,
    )
