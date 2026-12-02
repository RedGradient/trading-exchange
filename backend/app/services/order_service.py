from typing import Any, List

from sqlalchemy.ext.asyncio import AsyncSession

from app.aws import get_aws_client
from app.engine.models import Order as EngineOrder, OrderStatus
from app.engine.order_book import OrderBookSnapshot
from app.engine.registry import EngineRegistry
from app.models.orders import Order as OrderORM
from app.observability.metrics import (
    matching_duration_seconds,
    order_placement_stage_duration_seconds,
)
from app.schemas.order_book import OrderBookSnapshotEvent
from app.schemas.orders import OrderCreate
from app.schemas.trades import TradeEvent
from app.services.publish_service import publish_trade_events, publish_snapshot


class OrderNotFoundException(Exception):
    pass


class OrderNotCancellableException(Exception):
    pass


class OrderSyncError(Exception):
    """Engine state could not be synced to the database."""


_TERMINAL_STATUSES = frozenset(
    {
        OrderStatus.CANCELLED,
        OrderStatus.FILLED,
        OrderStatus.REJECTED,
    }
)


class OrderService:
    def __init__(
        self,
        sqs: Any | None = None,
        sns: Any | None = None,
    ) -> None:
        self._sqs = sqs if sqs is not None else get_aws_client("sqs")
        self._sns = sns if sns is not None else get_aws_client("sns")

    async def place_order(
        self,
        payload: OrderCreate,
        session: AsyncSession,
        registry: EngineRegistry,
        *,
        transport: str = "internal",
    ) -> OrderORM:
        list_of_trades: List[TradeEvent] = []

        stage_duration = order_placement_stage_duration_seconds.labels
        with stage_duration(transport=transport, stage="db_transaction").time():
            async with session.begin():
                with stage_duration(transport=transport, stage="db_connection").time():
                    await session.connection()

                # Create Order ORM
                order_orm = create_order_orm(payload)
                session.add(order_orm)
                with stage_duration(transport=transport, stage="db_flush").time():
                    await session.flush()

                # Convert to engine Order
                engine = registry.get_engine(payload.symbol)
                engine_order = to_engine_order(order_orm)

                # Match the order
                with matching_duration_seconds.labels(operation="place").time():
                    trades = engine.place(engine_order)

                # Update taker in database
                order_orm.remaining = engine_order.remaining
                order_orm.status = engine_order.status
                order_orm.sequence = engine_order.sequence

                for trade in trades:
                    # Get maker ORM
                    maker_orm = await session.get(OrderORM, trade.maker_order_id)

                    if maker_orm is None:
                        raise OrderSyncError(
                            f"Maker order {trade.maker_order_id} missing in database"
                        )

                    # Update maker in database
                    maker_orm.remaining -= trade.quantity
                    maker_orm.status = (
                        OrderStatus.FILLED
                        if maker_orm.remaining == 0
                        else OrderStatus.PARTIALLY_FILLED
                    )

                    list_of_trades.append(TradeEvent.from_trade_dto(trade))

        if list_of_trades:
            with stage_duration(transport=transport, stage="publish_trades_sqs").time():
                publish_trade_events(list_of_trades, self._sqs)

        # Publish the snapshot
        with matching_duration_seconds.labels(operation="snapshot").time():
            snapshot = engine.snapshot(10)
        with stage_duration(transport=transport, stage="publish_snapshot_sns").time():
            await publish_snapshot(
                OrderBookSnapshotEvent(
                    symbol=payload.symbol,
                    asks=snapshot["asks"],
                    bids=snapshot["bids"]
                ),
                self._sns
            )

        return order_orm

    async def get_order(self, order_id: int, session: AsyncSession) -> OrderORM:
        if (order := await session.get(OrderORM, order_id)) is None:
            raise OrderNotFoundException()
        return order

    async def cancel_order(
        self,
        order_id: int,
        session: AsyncSession,
        registry: EngineRegistry,
    ) -> OrderORM:
        if (order_orm := await session.get(OrderORM, order_id)) is None:
            raise OrderNotFoundException()

        if order_orm.status in _TERMINAL_STATUSES:
            raise OrderNotCancellableException()

        engine = registry.get_engine(order_orm.symbol)
        with matching_duration_seconds.labels(operation="cancel").time():
            engine_order = engine.cancel(order_id)
        if engine_order is None:
            raise OrderNotCancellableException()

        order_orm.status = engine_order.status
        await session.commit()

        return order_orm

    async def get_order_book(
        self, symbol: str, depth: int, registry: EngineRegistry
    ) -> OrderBookSnapshot:
        engine = registry.get_engine(symbol)
        with matching_duration_seconds.labels(operation="snapshot").time():
            return engine.snapshot(depth)


def create_order_orm(payload: OrderCreate) -> OrderORM:
    return OrderORM(
        user_id=payload.user_id,
        symbol=payload.symbol,
        side=payload.side,
        order_type=payload.type,
        price=payload.price,
        quantity=payload.quantity,
        remaining=payload.quantity,
        status=OrderStatus.OPEN,
        sequence=0,
    )


def to_engine_order(order_orm: OrderORM) -> EngineOrder:
    return EngineOrder(
        id=order_orm.id,
        symbol=order_orm.symbol,
        side=order_orm.side,
        type=order_orm.order_type,
        price=order_orm.price,
        quantity=order_orm.quantity,
        remaining=order_orm.remaining,
        status=order_orm.status,
        sequence=0,
    )
