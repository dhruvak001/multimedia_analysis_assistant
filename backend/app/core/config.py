"""Runtime configuration, read once from environment variables (and `.env`)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"

    # Persistence and coordination
    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "multimedia_assistant"
    redis_url: str = "redis://localhost:6379/0"

    # Security
    api_key: SecretStr | None = None
    mcp_api_key: SecretStr | None = None
    rate_limit_per_minute: int = 120
    allowed_hosts: str = "localhost,127.0.0.1,api"

    # Model provider. `mock` needs no key and analyses nothing.
    llm_provider: Literal["gemini", "mock"] = "gemini"
    gemini_api_key: SecretStr | None = None
    gemini_base_url: str | None = None  # used by tests
    gemini_chat_model: str = "gemini-3.5-flash-lite"
    gemini_vision_model: str = "gemini-3.5-flash-lite"
    gemini_transcribe_model: str = "gemini-transcribe-1"
    gemini_embed_model: str = "gemini-embedding-2"

    embedding_dimensions: int = 768
    # Two at a time stays within free-tier per-minute limits most of the time.
    model_concurrency: int = 2
    model_timeout_seconds: float = 120
    model_max_retries: int = 4

    # Ingestion limits
    staging_dir: Path = Path("/tmp/multimedia-staging")
    # Longer than any realistic processing backlog.
    staging_ttl_seconds: int = 21600
    max_upload_mb: int = 500
    # One request is held twice while staging, so keep this under half of STAGING_SIZE.
    max_request_mb: int = 800
    max_files_per_upload: int = 20
    max_video_seconds: int = 1800
    max_audio_seconds: int = 7200
    max_image_pixels: int = 60_000_000

    # Video sampling budget
    video_frame_interval_seconds: float = 2.0
    video_scene_threshold: float = 0.3
    video_max_frames: int = 60
    video_frame_batch_size: int = 6
    video_frame_max_side: int = 768
    video_change_ratio: float = 0.015

    # Processing
    worker_mode: Literal["queue", "inline"] = "queue"
    worker_concurrency: int = 2
    ffmpeg_timeout_seconds: float = 600
    job_timeout_seconds: int = 1800
    store_thumbnails: bool = True

    # Retrieval
    retrieval_top_k: int = 10
    retrieval_min_similarity: float = 0.15
    retrieval_relative_margin: float = 0.25
    answer_cache_ttl_seconds: int = 3600

    public_web_url: str = "http://localhost:3000"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8001
    mcp_allowed_hosts: str = "localhost:*,127.0.0.1:*"

    @model_validator(mode="after")
    def _guard_production(self) -> Settings:
        if self.app_env == "production" and self.llm_provider == "mock":
            raise ValueError("The mock provider produces no real analysis and is refused "
                             "when APP_ENV=production.")  # fmt: skip
        return self

    @property
    def models(self) -> dict[str, str]:
        if self.llm_provider == "mock":
            return dict.fromkeys(("chat", "vision", "transcription", "embedding"), "mock")
        return {
            "chat": self.gemini_chat_model,
            "vision": self.gemini_vision_model,
            "transcription": self.gemini_transcribe_model,
            "embedding": self.gemini_embed_model,
        }

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()


class Limits:
    """Fixed product limits that are not worth making configurable."""

    QUESTION_CHARS = 2000
    TITLE_CHARS = 120
    HISTORY_MESSAGES = 8
