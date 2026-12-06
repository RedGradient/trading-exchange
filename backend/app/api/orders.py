from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.aws import get_aws_client
from app.api.auth import CurrentUser
from app.engine.registry import EngineRegistry
from app.observability.metrics import order_placement_stage_duration_seconds
from app.schemas.order_book import OrderBookSnapshotPayload
from app.schemas.orders import OrderCreate, OrderResponse
from app.services.order_service import OrderNotFoundException, OrderService
from app.services.rate_limiting_service import RateLimiterType, rate_limiter
from app.session import get_db_session

router = APIRouter(
    prefix="/api",
    tags=["Orders"],
)

_ORDER_NOT_FOUND = {
    status.HTTP_404_NOT_FOUND: {
        "description": "Order with the given id does not exist.",
    },
}
_VALIDATION_ERROR = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "description": "Invalid request body or query parameters.",
    },
}


def get_engine_registry(request: Request) -> EngineRegistry:
    return request.app.state.registry


def get_order_service() -> OrderService:
    return OrderService(sqs=get_aws_client("sqs"))


@router.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place a new order to the order book",
    description=(
        "Creates an order in the database and submits it to the matching engine "
        "for the given symbol. LIMIT orders require `price`; MARKET orders must "
        "not include `price`. The order is matched immediately against the resting "
        "book; any remainder is added to the book (LIMIT) or discarded (MARKET)."
    ),
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "description": (
                "Invalid symbol for the engine or database constraint violation "
                "(for example, unknown `user_id`)."
            ),
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Failed to sync matching engine state to the database.",
        },
        **_VALIDATION_ERROR,
    },
    dependencies=[Depends(rate_limiter(RateLimiterType.PLACE_ORDER))],
)
async def place_order(
    payload: OrderCreate,
    current_user: CurrentUser,
    service: OrderService = Depends(get_order_service),
    session: AsyncSession = Depends(get_db_session),
    registry: EngineRegistry = Depends(get_engine_registry),
) -> OrderResponse:
    if payload.user_id != current_user.id:
        raise HTTPException(
            status_code=403, detail="Cannot place an order for another user"
        )
    order = await service.place_order(payload, session, registry, transport="http")
    with order_placement_stage_duration_seconds.labels(
        transport="http", stage="build_response"
    ).time():
        return OrderResponse.from_orm(order)


@router.get(
    "/orders/{order_id}",
    response_model=OrderResponse,
    summary="Get order by id",
    description="Returns the current persisted state of a single order.",
    responses=_ORDER_NOT_FOUND,  # type: ignore
    dependencies=[Depends(rate_limiter(RateLimiterType.READ_ORDER))],
)
async def get_order(
    order_id: Annotated[int, Path(description="Unique order identifier.", ge=1)],
    current_user: CurrentUser,
    service: OrderService = Depends(get_order_service),
    session: AsyncSession = Depends(get_db_session),
) -> OrderResponse:
    order = await service.get_order(order_id, session)
    if order.user_id != current_user.id:
        raise OrderNotFoundException()
    return OrderResponse.from_orm(order)


@router.post(
    "/orders/{order_id}/cancel",
    response_model=OrderResponse,
    summary="Cancel a resting order",
    description=(
        "Cancels a LIMIT order that is still open in the order book. "
        "Orders that are already filled, cancelled, rejected, or no longer "
        "resting in the in-memory book cannot be cancelled."
    ),
    responses={
        **_ORDER_NOT_FOUND,
        status.HTTP_409_CONFLICT: {
            "description": (
                "Order is in a terminal state or is not resting in the order book."
            ),
        },
    },
    dependencies=[Depends(rate_limiter(RateLimiterType.CANCEL_ORDER))],
)
async def cancel_order(
    order_id: Annotated[int, Path(description="Unique order identifier.", ge=1)],
    current_user: CurrentUser,
    service: OrderService = Depends(get_order_service),
    session: AsyncSession = Depends(get_db_session),
    registry: EngineRegistry = Depends(get_engine_registry),
) -> OrderResponse:
    order = await service.get_order(order_id, session)
    if order.user_id != current_user.id:
        raise OrderNotFoundException()
    order = await service.cancel_order(order_id, session, registry)
    return OrderResponse.from_orm(order)


@router.get(
    "/order_book/{symbol}",
    response_model=OrderBookSnapshotPayload,
    summary="Get order book snapshot",
    description=(
        "Returns aggregated bid and ask levels for a trading symbol. "
        "Each level is a `(price, total_quantity)` pair. "
        "An empty book is returned if the symbol has not traded yet."
    ),
    responses=_VALIDATION_ERROR,  # type: ignore
    dependencies=[Depends(rate_limiter(RateLimiterType.READ_ORDER_BOOK))],
)
async def get_order_book(
    symbol: Annotated[
        str,
        Path(description="Trading pair symbol, for example `BTC-USD`."),
    ],
    depth: Annotated[
        int,
        Query(
            description="Maximum number of price levels per side.",
            ge=1,
            le=100,
        ),
    ] = 10,
    registry: EngineRegistry = Depends(get_engine_registry),
    service: OrderService = Depends(get_order_service),
) -> OrderBookSnapshotPayload:
    book = await service.get_order_book(symbol, depth, registry)
    return OrderBookSnapshotPayload(
        symbol=symbol,
        asks=book["asks"],
        bids=book["bids"],
    )
