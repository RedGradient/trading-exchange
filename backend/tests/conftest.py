import os
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio

from app.api.orders import get_order_service
from app.config import settings
from app.engine.registry import EngineRegistry
from app.main import app
from app.models.base import Base
from app.services.order_service import OrderService
from app.session import get_db_session
from helpers import empty_engine
from helpers import filled_engine as build_filled_engine
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


@pytest.fixture
def engine():
    return empty_engine()


@pytest.fixture
def filled_engine():
    return build_filled_engine(
        asks=[
            ("101", "5"),
            ("102", "8"),
            ("103", "12"),
            ("104", "6"),
            ("105", "15"),
        ],
        bids=[
            ("99", "4"),
            ("98", "10"),
            ("97", "7"),
            ("96", "20"),
            ("95", "3"),
        ],
    )


@pytest_asyncio.fixture
async def db_sessionmaker() -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    yield sessionmaker
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(
    db_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession]:
    async with db_sessionmaker() as session:
        yield session


@pytest_asyncio.fixture
async def rest_client(
    db_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    redis_client: MagicMock,
) -> AsyncGenerator[httpx.AsyncClient]:
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr("test-signing-key-" * 4))
    monkeypatch.setattr(settings, "jwt_access_token_minutes", 15)
    monkeypatch.setattr(settings, "ws_allowed_origins", ["http://localhost:8000"])
    monkeypatch.setattr("app.api.auth.get_sessionmaker", lambda: db_sessionmaker)

    async def override_session() -> AsyncGenerator[AsyncSession]:
        async with db_sessionmaker() as session:
            yield session

    def override_order_service() -> OrderService:
        return OrderService(sqs=MagicMock(), sns=MagicMock())

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_db_session] = override_session
    app.dependency_overrides[get_order_service] = override_order_service
    app.state.registry = EngineRegistry()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


@pytest_asyncio.fixture
async def api_client(
    rest_client: httpx.AsyncClient,
) -> AsyncGenerator[httpx.AsyncClient]:
    """Register a test user and yield a client authenticated with their access token."""

    credentials = {
        "username": "order-user",
        "password": "order-password"
    }
    registration = await rest_client.post("/api/auth/register", json=credentials)
    assert registration.status_code == 201
    login = await rest_client.post("/api/auth/login", json=credentials)
    assert login.status_code == 200
    rest_client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
    yield rest_client


@pytest.fixture
def redis_client(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Provide a Redis mock for requests and lifespan without a Redis server."""

    client = MagicMock(spec=Redis)
    client.eval = AsyncMock(return_value=[1, 1000])
    client.aclose = AsyncMock()
    # Starlette State stores attributes in _state, not __dict__; setitem lets
    # pytest restore nested patches correctly without deleting "redis" twice.
    monkeypatch.setitem(app.state._state, "redis", client)

    redis_class = MagicMock()
    redis_class.from_url.return_value = client
    monkeypatch.setattr("app.main.Redis", redis_class)

    return client


@pytest_asyncio.fixture
async def rest_client_with_redis(
    api_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[httpx.AsyncClient]:
    """Yield an authenticated client with real Redis, clearing the test database before and after use."""

    # Use a dedicated test Redis instance.
    url = os.environ.get("TEST_REDIS_URL")
    if url is None:
        pytest.skip("TEST_REDIS_URL is not configured")

    async with Redis.from_url(url) as client:
        await client.ping()
        # Clear the dedicated test database before each test.
        await client.flushdb()
        # Patch State's backing mapping so pytest restores the previous Redis mock.
        monkeypatch.setitem(app.state._state, "redis", client)
        try:
            yield api_client
        finally:
            # Remove test data even if the test fails.
            await client.flushdb()
