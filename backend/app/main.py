import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Response
import prometheus_client
from redis.asyncio import Redis

from app.api.auth import router as auth_router
from app.api.orders import router
from app.api.websocket import ws_router
from app.config import settings
from app.engine.registry import EngineRegistry
from app.exception_handlers import register_exception_handlers
from app.middlewares.prometheus import PrometheusMiddleware
from app.services.ws_manager import ws_fanout_loop
from app.session import close_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = Redis.from_url(settings.redis_url)
    app.state.registry = EngineRegistry()
    task = asyncio.create_task(ws_fanout_loop())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    await app.state.redis.aclose()
    await close_db()


app = FastAPI(
    title="Trading Exchange API",
    description="REST API for placing orders, reading order state, and viewing the order book.",
    lifespan=lifespan,
)
register_exception_handlers(app)
app.include_router(auth_router)
app.include_router(router)
app.include_router(ws_router)
app.add_middleware(PrometheusMiddleware)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(
        prometheus_client.generate_latest(),
        media_type=prometheus_client.CONTENT_TYPE_LATEST
    )


frontend_dist = Path("/opt/frontend/dist")
if (frontend_dist / "index.html").is_file():
    app.frontend("/", directory=frontend_dist, fallback=None)
