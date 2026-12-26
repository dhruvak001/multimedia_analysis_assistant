"""Application errors. Every error reaches clients as `{"error": {code, message}}`."""

from __future__ import annotations


class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ValidationError(AppError):
    status_code = 422
    code = "validation_error"


class UnsupportedMediaError(ValidationError):
    status_code = 415
    code = "unsupported_media"


class CorruptMediaError(ValidationError):
    code = "corrupt_media"


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "payload_too_large"


class StorageFullError(AppError):
    status_code = 507
    code = "storage_full"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class RateLimitError(AppError):
    status_code = 429
    code = "rate_limited"


class ProviderError(AppError):
    """An AI provider failed. The message is safe to show to users."""

    status_code = 502
    code = "provider_error"


class ProviderQuotaError(ProviderError):
    status_code = 429
    code = "quota_exhausted"


class ProviderConfigError(ProviderError):
    """Missing or rejected credentials, unknown model, and similar setup faults."""

    status_code = 503
    code = "provider_not_configured"
