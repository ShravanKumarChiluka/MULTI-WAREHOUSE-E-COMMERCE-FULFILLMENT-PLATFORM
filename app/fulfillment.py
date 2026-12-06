from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import Payment, Shipment, UserRole
from app.schemas import (
    FulfillmentActionRequest,
    PaymentResponse,
    ReservationExpiryResponse,
    ShipmentResponse,
)
from app.services.fulfillment import (
    execute_order_payment,
    execute_order_shipment,
    expire_stale_reservations,
)

router = APIRouter(prefix="/fulfillment", tags=["fulfillment"])

FULFILLMENT_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
    UserRole.API_CLIENT.value,
)
ADMIN_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
)


def _session_factory_from_db(db: AsyncSession) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db.bind, expire_on_commit=False, class_=AsyncSession)


@router.post("/orders/{order_id}/pay", response_model=PaymentResponse)
async def pay_order(
    order_id: int,
    request: FulfillmentActionRequest | None = None,
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    principal: Principal = Depends(require_roles(*FULFILLMENT_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> PaymentResponse:
    organization_id = require_organization_id(principal)
    session_factory = _session_factory_from_db(db)
    await db.close()
    payment = await execute_order_payment(
        session_factory,
        organization_id=organization_id,
        order_id=order_id,
        outcome=request.outcome if request is not None else None,
        actor=principal,
        correlation_id=x_correlation_id.strip() if x_correlation_id and x_correlation_id.strip() else None,
    )
    return PaymentResponse.model_validate(payment)


@router.post("/orders/{order_id}/ship", response_model=ShipmentResponse)
async def ship_order(
    order_id: int,
    request: FulfillmentActionRequest | None = None,
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    principal: Principal = Depends(require_roles(*FULFILLMENT_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> ShipmentResponse:
    organization_id = require_organization_id(principal)
    session_factory = _session_factory_from_db(db)
    await db.close()
    shipment = await execute_order_shipment(
        session_factory,
        organization_id=organization_id,
        order_id=order_id,
        outcome=request.outcome if request is not None else None,
        actor=principal,
        correlation_id=x_correlation_id.strip() if x_correlation_id and x_correlation_id.strip() else None,
    )
    return ShipmentResponse.model_validate(shipment)


@router.get("/orders/{order_id}/payment", response_model=PaymentResponse)
async def get_order_payment(
    order_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> PaymentResponse:
    organization_id = require_organization_id(principal)
    payment = await db.scalar(
        select(Payment).where(Payment.order_id == order_id, Payment.organization_id == organization_id)
    )
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment not found")
    return PaymentResponse.model_validate(payment)


@router.get("/orders/{order_id}/shipment", response_model=ShipmentResponse)
async def get_order_shipment(
    order_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> ShipmentResponse:
    organization_id = require_organization_id(principal)
    shipment = await db.scalar(
        select(Shipment).where(Shipment.order_id == order_id, Shipment.organization_id == organization_id)
    )
    if shipment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shipment not found")
    return ShipmentResponse.model_validate(shipment)


@router.post("/reservations/expire", response_model=ReservationExpiryResponse)
async def expire_reservations_endpoint(
    principal: Principal = Depends(require_roles(*ADMIN_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> ReservationExpiryResponse:
    organization_id = require_organization_id(principal)
    expired_ids = await expire_stale_reservations(db, organization_id=organization_id)
    return ReservationExpiryResponse(
        expired_reservation_ids=expired_ids,
        expired_count=len(expired_ids),
    )
