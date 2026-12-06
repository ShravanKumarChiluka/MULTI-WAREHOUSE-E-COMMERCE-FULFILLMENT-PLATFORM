from fastapi import FastAPI

from app.auth import router as auth_router
from app.core.config import get_settings
from app.events import router as events_router
from app.fulfillment import router as fulfillment_router
from app.inventory import router as inventory_router
from app.orders import router as orders_router
from app.products import router as products_router
from app.warehouses import router as warehouses_router
from app.webhooks import router as webhooks_router

settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.6.0")
app.include_router(auth_router)
app.include_router(warehouses_router)
app.include_router(products_router)
app.include_router(inventory_router)
app.include_router(orders_router)
app.include_router(events_router)
app.include_router(fulfillment_router)
app.include_router(webhooks_router)


@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
