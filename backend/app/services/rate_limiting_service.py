from collections.abc import Awaitable, Callable
from enum import StrEnum

from fastapi import HTTPException, status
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
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Client address is unavailable",
                )
            key = f"rate_limit:{limiter_type.value}:ip:{request.client.host}"
            await check_rate_limit(request, key)

        return ip_dependency

    from app.api.auth import CurrentUser

    async def dependency(
        request: Request,
        current_user: CurrentUser,
    ) -> None:
        key = f"rate_limit:{limiter_type.value}:user:{current_user.id}"
        await check_rate_limit(request, key)

    return dependency


async def check_rate_limit(request: Request, key: str) -> None:
    """Check a fixed-window counter using the shared rate limit settings."""
    redis: Redis = request.app.state.redis
    try:
        count, ttl_ms = await redis.eval(
            _CHECK_RATE_LIMIT,
            1,
            key,
            settings.order_rate_limit_window_seconds * 1000,
        )
    except RedisError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Rate limiter is unavailable",
        ) from exc

    if count > settings.order_rate_limit_requests:
        retry_after = max(1, (ttl_ms + 999) // 1000)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
