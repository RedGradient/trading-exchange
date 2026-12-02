from prometheus_client import Counter, Gauge, Histogram

http_requests_total = Counter(
    "http_requests_total",
    "Total completed HTTP requests by method, route template, and status code",
    ["method", "path", "status"],
)

http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds by method and route template",
    ["method", "path"],
    buckets=(*Histogram.DEFAULT_BUCKETS[:-1], 15.0, 30.0, 60.0, float("inf")),
)

matching_duration_seconds = Histogram(
    "matching_duration_seconds",
    "Matching engine operation duration in seconds",
    ["operation"],
)

order_placement_stage_duration_seconds = Histogram(
    "order_placement_stage_duration_seconds",
    "Wall-clock duration of order placement stages in seconds",
    ["transport", "stage"],
    buckets=(*Histogram.DEFAULT_BUCKETS[:-1], 15.0, 30.0, 60.0, float("inf")),
)

settlement_attempts_total = Counter(
    "settlement_attempts_total",
    "Total settlement processing attempts by outcome",
    ["outcome"],
)

db_pool_connections_in_use = Gauge(
    "db_pool_connections_in_use",
    "Number of database connections currently checked out from the pool",
)

db_pool_connection_hold_seconds = Histogram(
    "db_pool_connection_hold_seconds",
    "Time in seconds a database connection stays checked out from the pool",
    buckets=(*Histogram.DEFAULT_BUCKETS[:-1], 15.0, 30.0, 60.0, float("inf")),
)

db_pool_checkout_timeouts_total = Counter(
    "db_pool_checkout_timeouts_total",
    "Total timeouts waiting to check out a database connection",
)

settlement_queue_wait_seconds = Histogram(
    "settlement_queue_wait_seconds",
    "Time in seconds from enqueueing a settlement message to the start of processing",
)

ws_connections_active = Gauge(
    "ws_connections_active",
    "Number of active WebSocket connections",
)

ws_messages_sent_total = Counter(
    "ws_messages_sent_total",
    "Total WebSocket message send attempts by outcome",
    ["outcome"],
)


def record_http_request(
    method: str,
    path: str,
    status_code: int,
    duration_seconds: float,
) -> None:
    status = str(status_code)
    http_requests_total.labels(method=method, path=path, status=status).inc()
    http_request_duration_seconds.labels(method=method, path=path).observe(
        duration_seconds
    )
