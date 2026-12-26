"""Integration fixtures: real MongoDB, Redis and ffmpeg; scripted models.

Point TEST_MONGO_URL / TEST_REDIS_URL at running services (the compose `tests`
service does this).
"""

from __future__ import annotations

import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from app.container import Container
from app.core.config import Settings
from app.main import create_app
from tests.fakes import SAMPLES, ScriptedChat, scripted_providers

MONGO_URL = os.environ.get("TEST_MONGO_URL", "mongodb://localhost:27017")
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture(scope="session")
def database_name() -> str:
    try:
        client: MongoClient = MongoClient(MONGO_URL, serverSelectionTimeoutMS=2000)
        client.admin.command("ping")
    except PyMongoError:
        pytest.skip(f"MongoDB is not reachable at {MONGO_URL}")
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    name = f"mma_test_{uuid4().hex[:8]}"
    yield name
    client.drop_database(name)


def make_settings(database_name: str, staging: Path, **overrides: object) -> Settings:
    values: dict = {
        "app_env": "test",
        "llm_provider": "mock",
        "mongo_url": MONGO_URL,
        "mongo_db": database_name,
        "redis_url": REDIS_URL,
        "staging_dir": staging,
        "worker_mode": "inline",
        "rate_limit_per_minute": 0,
        "api_key": None,
        "allowed_hosts": "test",
        "log_level": "WARNING",
    }
    return Settings(_env_file=None, **(values | overrides))  # type: ignore[call-arg]


@pytest.fixture
def settings(database_name: str, tmp_path: Path) -> Settings:
    return make_settings(database_name, tmp_path / "staging")


@pytest.fixture
async def container(settings: Settings) -> AsyncIterator[Container]:
    instance = Container(settings, providers=scripted_providers())
    await instance.startup()
    yield instance
    await instance.shutdown()


@pytest.fixture
def chat(container: Container) -> ScriptedChat:
    return container.providers.chat  # type: ignore[return-value]


@pytest.fixture
async def client(container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container.settings, container)
    app.state.container = container
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


async def new_conversation(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/conversations", json={})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def upload(
    client: httpx.AsyncClient, container: Container, conversation_id: str, *names: str
) -> dict:
    files = [("files", (name, (SAMPLES / name).read_bytes())) for name in names]
    response = await client.post(f"/api/conversations/{conversation_id}/media", files=files)
    assert response.status_code == 202, response.text
    await container.drain()
    listed = await client.get(f"/api/conversations/{conversation_id}/media")
    return {m["filename"]: m for m in listed.json()["media"]}
