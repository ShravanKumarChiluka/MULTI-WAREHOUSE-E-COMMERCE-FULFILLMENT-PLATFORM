from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import Order, OrderStatus, UserRole
from app.schemas import OrderCreate, OrderResponse, OrderTransitionRequest
from app.services.orders import (
    create_order_with_allocation,
    get_order_for_org,
    transition_order_status,
)

router = APIRouter(prefix="/orders", tags=["orders"])

ORDER_WRITE_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
    UserRole.API_CLIENT.value,
)


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(
    request: OrderCreate,
    response: Response,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=128),
    correlation_id: str | None = Header(default=None, alias="X-Correlation-ID", max_length=64),
    principal: Principal = Depends(require_roles(*ORDER_WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    organization_id = require_organization_id(principal)
    cleaned_correlation_id = correlation_id.strip() if correlation_id and correlation_id.strip() else None
    order, created = await create_order_with_allocation(
        db,
        organization_id=organization_id,
        idempotency_key=idempotency_key.strip(),
        request=request,
        actor=principal,
        correlation_id=cleaned_correlation_id,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return OrderResponse.model_validate(order)


@router.get("", response_model=list[OrderResponse])
async def list_orders(
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[OrderResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.allocations),
            selectinload(Order.status_history),
        )
        .where(Order.organization_id == organization_id)
        .order_by(Order.id.desc())
    )
    if status_filter is not None:
        stmt = stmt.where(Order.status == status_filter.value)
    orders = (await db.scalars(stmt)).all()
    return [OrderResponse.model_validate(order) for order in orders]


@router.get("/{order_id}", response_model=OrderResponse)
async def get_order(
    order_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    organization_id = require_organization_id(principal)
    order = await get_order_for_org(db, organization_id, order_id)
    return OrderResponse.model_validate(order)


@router.post("/{order_id}/transition", response_model=OrderResponse)
async def transition_order(
    order_id: int,
    request: OrderTransitionRequest,
    correlation_id: str | None = Header(default=None, alias="X-Correlation-ID", max_length=64),
    principal: Principal = Depends(require_roles(*ORDER_WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> OrderResponse:
    organization_id = require_organization_id(principal)
    cleaned_correlation_id = correlation_id.strip() if correlation_id and correlation_id.strip() else None
    order = await get_order_for_org(db, organization_id, order_id)
    updated = await transition_order_status(
        db,
        order=order,
        to_status=request.to_status.value,
        reason=request.reason,
        actor=principal,
        commit=True,
        correlation_id=cleaned_correlation_id,
    )
    return OrderResponse.model_validate(updated)
