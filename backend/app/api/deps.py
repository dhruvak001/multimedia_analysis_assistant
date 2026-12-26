"""Shared route dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.container import Container


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def rate_limited(action: str):
    async def dependency(request: Request, container: ContainerDep) -> None:
        client = request.client.host if request.client else "unknown"
        await container.cache.rate_limit(client, action, container.settings.rate_limit_per_minute)

    return Depends(dependency)
