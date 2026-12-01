from time import perf_counter
from typing import Any

from sqlalchemy import event
from sqlalchemy.exc import TimeoutError
from sqlalchemy.pool import (
    AsyncAdaptedQueuePool,
    ConnectionPoolEntry,
    PoolProxiedConnection,
)

from app.observability.metrics import (
    db_pool_checkout_timeouts_total,
    db_pool_connection_hold_seconds,
    db_pool_connections_in_use,
)

_CHECKED_OUT_AT = "metrics_checkout_started_at"


class InstrumentedAsyncQueuePool(AsyncAdaptedQueuePool):
    def connect(self) -> PoolProxiedConnection:
        try:
            return super().connect()
        except TimeoutError:
            db_pool_checkout_timeouts_total.inc()
            raise


def instrument_pool(pool: AsyncAdaptedQueuePool) -> None:
    event.listen(pool, "checkout", _record_checkout)
    event.listen(pool, "checkin", _record_release)
    event.listen(pool, "detach", _record_release)


def _record_checkout(
    _connection: Any,
    record: ConnectionPoolEntry,
    _proxy: PoolProxiedConnection,
) -> None:
    record.record_info[_CHECKED_OUT_AT] = perf_counter()
    db_pool_connections_in_use.inc()


def _record_release(_connection: Any, record: ConnectionPoolEntry) -> None:
    started_at = record.record_info.pop(_CHECKED_OUT_AT, None)
    if started_at is not None:
        db_pool_connection_hold_seconds.observe(perf_counter() - started_at)
        db_pool_connections_in_use.dec()
