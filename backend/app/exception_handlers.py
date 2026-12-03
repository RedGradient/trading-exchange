import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.engine.matching_engine import SymbolMismatchError
from app.services.auth_service import (
    AuthConfigurationError,
    InvalidCredentialsError,
    UsernameAlreadyExistsError,
)
from app.services.order_service import (
    OrderNotCancellableException,
    OrderNotFoundException,
    OrderSyncError,
)
from app.services.rate_limiting_service import (
    ClientAddressUnavailable,
    RateLimitExceeded,
    RateLimiterUnavailable,
)

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_exceeded_handler(
        _request: Request, exc: RateLimitExceeded
    ) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded"},
            headers={"Retry-After": str(exc.retry_after)},
        )

    @app.exception_handler(RateLimiterUnavailable)
    async def rate_limiter_unavailable_handler(
        _request: Request, _exc: RateLimiterUnavailable
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Service temporarily unavailable. Please try again later."},
        )

    @app.exception_handler(ClientAddressUnavailable)
    async def client_address_unavailable_handler(
        _request: Request, _exc: ClientAddressUnavailable
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"detail": "Client address is unavailable"},
        )

    @app.exception_handler(InvalidCredentialsError)
    async def invalid_credentials_handler(
        _request: Request, _exc: InvalidCredentialsError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid credentials or expired token"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(AuthConfigurationError)
    async def auth_configuration_handler(
        _request: Request, _exc: AuthConfigurationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=503, content={"detail": "JWT_SECRET_KEY is not configured"}
        )

    @app.exception_handler(UsernameAlreadyExistsError)
    async def username_already_exists_handler(
        _request: Request, _exc: UsernameAlreadyExistsError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409, content={"detail": "Username already exists"}
        )

    @app.exception_handler(OrderNotFoundException)
    async def order_not_found_handler(
        _request: Request,
        _exc: OrderNotFoundException,
    ) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "Order not found"})

    @app.exception_handler(OrderNotCancellableException)
    async def order_not_cancellable_handler(
        _request: Request,
        _exc: OrderNotCancellableException,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": "Order cannot be cancelled"},
        )

    @app.exception_handler(SymbolMismatchError)
    async def symbol_mismatch_handler(
        _request: Request,
        _exc: SymbolMismatchError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"detail": "Order symbol does not match engine symbol"},
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(
        _request: Request,
        exc: IntegrityError,
    ) -> JSONResponse:
        logger.exception("Database integrity error", exc_info=exc)
        return JSONResponse(
            status_code=400,
            content={"detail": "Request violates database constraints"},
        )

    @app.exception_handler(OrderSyncError)
    async def order_sync_error_handler(
        _request: Request,
        _exc: OrderSyncError,
    ) -> JSONResponse:
        logger.exception("Order sync error")
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal order processing error"},
        )
