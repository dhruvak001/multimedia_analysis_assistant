"""FastAPI application factory."""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes import approvals, conversations, evidence, health, media, questions
from app.container import Container
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.logging import request_id_var

log = logging.getLogger(__name__)


def _error(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body: dict = {"error": {"code": code, "message": message, "request_id": request_id_var.get()}}
    if details:
        body["error"]["details"] = details
    return JSONResponse(body, status_code=status)


def _refuse(request: Request, settings: Settings) -> JSONResponse | None:
    key = settings.api_key.get_secret_value() if settings.api_key else ""
    if key and request.url.path != "/api/health":
        supplied = request.headers.get("x-api-key", "")
        if not hmac.compare_digest(supplied.encode(), key.encode()):
            return _error(401, "unauthorized", "A valid X-API-Key header is required.")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > settings.max_request_mb * 1024 * 1024:
        return _error(
            413,
            "payload_too_large",
            f"One upload is limited to {settings.max_request_mb} MB in total.",
        )
    if request.headers.get("content-type", "").startswith("multipart/") and not length:
        return _error(411, "length_required", "Uploads must declare their length.")
    return None


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or (container.settings if container else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or Container(settings)
        await app.state.container.startup()
        await app.state.container.verify_provider()
        for problem in app.state.container.provider_problems():
            log.warning("configuration problem", extra={"problem": problem})
        yield
        await app.state.container.shutdown()

    app = FastAPI(title="Multimedia Analysis Assistant", version="1.0.0", lifespan=lifespan)

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("x-request-id", "")[:64] or uuid4().hex[:16]
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            # Checked here, before the body is read and spooled.
            if refusal := _refuse(request, settings):
                return refusal
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled error", extra={"path": request.url.path})
                response = _error(500, "internal_error", "Something went wrong on the server.")
            response.headers["X-Request-ID"] = request_id
            if not request.url.path.endswith("/health"):
                log.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status": response.status_code,
                        "ms": int((time.perf_counter() - started) * 1000),
                    },
                )
            return response
        finally:
            request_id_var.reset(token)

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"][1:])
        return _error(422, "validation_error", f"{where}: {first['msg']}".lstrip(": "))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return _error(exc.status_code, "http_error", str(exc.detail))

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=[h.strip() for h in settings.allowed_hosts.split(",") if h.strip()],
    )

    for router in (
        health.router,
        conversations.router,
        media.router,
        questions.router,
        approvals.router,
        evidence.router,
    ):
        app.include_router(router, prefix="/api")
    return app
