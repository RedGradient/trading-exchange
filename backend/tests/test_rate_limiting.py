import asyncio
from unittest.mock import MagicMock

import pytest
from httpx import AsyncClient
from redis.exceptions import ConnectionError, TimeoutError

from app.config import settings
from app.main import app

# Apply the asyncio marker to all tests in this module.
pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("method", "endpoint"),
    [
        ("POST", "/api/orders"),
        ("GET", "/api/orders/1"),
        ("POST", "/api/orders/1/cancel"),
        ("GET", "/api/order_book/BTC-USD"),
        ("POST", "/api/auth/register"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/refresh"),
        ("POST", "/api/auth/logout"),
    ],
)
async def test_endpoint_rate_limit(
    api_client: AsyncClient,
    redis_client: MagicMock,
    method: str,
    endpoint: str,
) -> None:
    redis_client.eval.return_value = [
        settings.order_rate_limit_requests + 1,
        1500,
    ]

    response = await api_client.request(method, endpoint)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "2"


async def test_rate_limit_boundary(
    rest_client_with_redis: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Allow exactly N requests within a window and reject request N+1."""

    monkeypatch.setattr(settings, "order_rate_limit_requests", 3)
    monkeypatch.setattr(settings, "order_rate_limit_window_seconds", 60)

    for _ in range(3):
        response = await rest_client_with_redis.get("/api/order_book/BTC-USD")
        assert response.status_code == 200

    response = await rest_client_with_redis.get("/api/order_book/BTC-USD")
    assert response.status_code == 429
    assert response.json() == {"detail": "Rate limit exceeded"}
    assert 1 <= int(response.headers["Retry-After"]) <= 60


async def test_rate_limit_window_expires_without_extension(
    rest_client_with_redis: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "order_rate_limit_requests", 2)
    monkeypatch.setattr(settings, "order_rate_limit_window_seconds", 1)
    client = rest_client_with_redis
    redis = app.state.redis
    key = "rate_limit:read_order_book:ip:127.0.0.1"

    response = await client.get("/api/order_book/BTC-USD")
    assert response.status_code == 200
    expires_at = await redis.pexpiretime(key)
    assert expires_at > 0

    await asyncio.sleep(0.05)
    response = await client.get("/api/order_book/BTC-USD")
    assert response.status_code == 200
    # Later requests must preserve the original expiration timestamp.
    assert await redis.pexpiretime(key) == expires_at

    response = await client.get("/api/order_book/BTC-USD")
    assert response.status_code == 429
    assert await redis.pexpiretime(key) == expires_at

    # Wait for Redis expiry with a deadline instead of relying on exact timing.
    async with asyncio.timeout(5):
        while await redis.exists(key):
            await asyncio.sleep(0.05)

    response = await client.get("/api/order_book/BTC-USD")
    assert response.status_code == 200


async def test_rate_limits_are_independent_between_users(
    rest_client_with_redis: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exhausting one user's limit must not consume another user's allowance."""

    client = rest_client_with_redis
    first_user_headers = {"Authorization": client.headers["Authorization"]}
    credentials = {"username": "second-user", "password": "second-password"}
    registration = await client.post("/api/auth/register", json=credentials)
    assert registration.status_code == 201
    login = await client.post("/api/auth/login", json=credentials)
    assert login.status_code == 200
    second_user_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    monkeypatch.setattr(settings, "order_rate_limit_requests", 2)
    monkeypatch.setattr(settings, "order_rate_limit_window_seconds", 60)
    endpoint = "/api/orders/1"

    # No order exists: 404 means the request passed the rate limit check.
    for _ in range(2):
        response = await client.get(endpoint, headers=first_user_headers)
        assert response.status_code == 404

    response = await client.get(endpoint, headers=first_user_headers)
    assert response.status_code == 429

    response = await client.get(endpoint, headers=second_user_headers)
    assert response.status_code == 404


@pytest.mark.parametrize("error_type", [ConnectionError, TimeoutError])
async def test_rate_limiter_unavailable(
    api_client: AsyncClient,
    redis_client: MagicMock,
    error_type: type[Exception],
) -> None:
    redis_client.eval.side_effect = error_type("Redis unavailable")

    response = await api_client.get("/api/order_book/BTC-USD")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Service temporarily unavailable. Please try again later."
    }
