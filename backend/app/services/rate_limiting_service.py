from collections.abc import Awaitable, Callable
from enum import StrEnum
from math import ceil

from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.requests import Request

from app.config import settings

_CHECK_RATE_LIMIT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('PEXPIRE', KEYS[1], ARGV[1])
end
return {count, redis.call('PTTL', KEYS[1])}
"""


class RateLimiterType(StrEnum):
    PLACE_ORDER = "place_order"
    CANCEL_ORDER = "cancel_order"
    READ_ORDER = "read_order"
    READ_ORDER_BOOK = "read_order_book"
    REFRESH = "refresh"
    LOGOUT = "logout"
    LOGIN = "login"
    REGISTER = "register"


class RateLimitExceeded(Exception):
    """The request exceeds its limit; retry_after is measured in seconds."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("Rate limit exceeded")
        self.retry_after = retry_after


class RateLimiterUnavailable(Exception):
    """Redis could not perform the rate limit check."""


class ClientAddressUnavailable(Exception):
    """The client address required for an IP limit is unavailable."""


def rate_limiter(limiter_type: RateLimiterType) -> Callable[..., Awaitable[None]]:
    """Create a rate limit dependency identified by user ID or client IP."""
    if limiter_type in (
        RateLimiterType.LOGIN,
        RateLimiterType.REGISTER,
        RateLimiterType.REFRESH,
        RateLimiterType.LOGOUT,
        RateLimiterType.READ_ORDER_BOOK,
    ):

        async def ip_dependency(request: Request) -> None:
            if request.client is None:
                raise ClientAddressUnavailable()
            key = f"rate_limit:{limiter_type.value}:ip:{request.client.host}"
            await check_rate_limit(request.app.state.redis, key)

        return ip_dependency

    from app.api.auth import CurrentUser

    async def dependency(
        request: Request,
        current_user: CurrentUser,
    ) -> None:
        key = f"rate_limit:{limiter_type.value}:user:{current_user.id}"
        await check_rate_limit(request.app.state.redis, key)

    return dependency


async def check_rate_limit(redis: Redis, key: str) -> None:
    """Check a fixed-window counter using the shared rate limit settings."""

    try:
        count, ttl_ms = await redis.eval(
            _CHECK_RATE_LIMIT,
            1,
            key,
            settings.order_rate_limit_window_seconds * 1000,
        )
    except RedisError as exc:
        raise RateLimiterUnavailable() from exc

    if count > settings.order_rate_limit_requests:
        retry_after = max(1, ceil(ttl_ms / 1000))
        raise RateLimitExceeded(retry_after)
