import asyncio
import logging
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import aio_pika
from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import router as auth_router
from app.core.config import get_settings
from app.db import get_db
from app.events import router as events_router
from app.fulfillment import router as fulfillment_router
from app.inventory import router as inventory_router
from app.observability import (
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    configure_logging,
    correlation_id_ctx,
)
from app.orders import router as orders_router
from app.products import router as products_router
from app.warehouses import router as warehouses_router
from app.webhooks import router as webhooks_router

configure_logging()
logger = logging.getLogger(__name__)

settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.7.0")
app.include_router(auth_router)
app.include_router(warehouses_router)
app.include_router(products_router)
app.include_router(inventory_router)
app.include_router(orders_router)
app.include_router(events_router)
app.include_router(fulfillment_router)
app.include_router(webhooks_router)


@app.middleware("http")
async def observability_middleware(request: Request, call_next):
    corr_id = request.headers.get("X-Correlation-ID") or str(uuid4())
    token = correlation_id_ctx.set(corr_id)
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Correlation-ID"] = corr_id
        return response
    finally:
        elapsed = time.perf_counter() - start
        route = request.scope.get("route")
        path_label = route.path if route is not None else request.url.path
        HTTP_REQUESTS_TOTAL.labels(request.method, path_label, str(status_code)).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(request.method, path_label).observe(elapsed)
        logger.info(
            "http_request",
            extra={
                "correlation_id": corr_id,
                "method": request.method,
                "path": path_label,
                "status_code": status_code,
                "duration_ms": round(elapsed * 1000, 2),
            },
        )
        correlation_id_ctx.reset(token)


UI_HTML_PATH = Path(__file__).resolve().parent / "static" / "index.html"


@app.get("/", include_in_schema=False)
@app.get("/ui", include_in_schema=False)
async def control_plane_ui() -> FileResponse:
    return FileResponse(UI_HTML_PATH)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok"}


async def _check_redis(redis_url: str) -> str:
    parsed = urlparse(redis_url)
    host = parsed.hostname or "redis"
    port = parsed.port or 6379
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=2.0)
    try:
        writer.write(b"*1\r\n$4\r\nPING\r\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=2.0)
        if not line.startswith(b"+PONG"):
            raise RuntimeError(f"Unexpected Redis response: {line!r}")
    finally:
        writer.close()
        await writer.wait_closed()
    return "ok"


@app.get("/ready", tags=["system"])
async def ready(db: AsyncSession = Depends(get_db)) -> Response:
    checks: dict[str, str] = {}
    all_ok = True

    try:
        await db.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:
        checks["postgres"] = f"error: {exc.__class__.__name__}"
        all_ok = False

    try:
        checks["redis"] = await _check_redis(settings.redis_url)
    except Exception as exc:
        checks["redis"] = f"error: {exc.__class__.__name__}"
        all_ok = False

    try:
        conn = await aio_pika.connect(settings.rabbitmq_url, timeout=2.0)
        await conn.close()
        checks["rabbitmq"] = "ok"
    except Exception as exc:
        checks["rabbitmq"] = f"error: {exc.__class__.__name__}"
        all_ok = False

    if not all_ok:
        return JSONResponse(status_code=503, content={"status": "not_ready", "checks": checks})
    return JSONResponse(status_code=200, content={"status": "ready", "checks": checks})


@app.get("/metrics", tags=["system"])
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
