from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import (
    InventoryItem,
    InventoryMovement,
    InventoryReservation,
    ReservationStatus,
    UserRole,
)
from app.schemas import (
    InventoryAdjustRequest,
    InventoryItemResponse,
    InventoryMovementResponse,
    InventoryReleaseRequest,
    InventoryReservationResponse,
    InventoryReserveRequest,
)
from app.services.inventory import adjust_inventory, release_reservation, reserve_inventory

router = APIRouter(prefix="/inventory", tags=["inventory"])

MANAGER_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
)
RESERVATION_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
    UserRole.API_CLIENT.value,
)


@router.get("", response_model=list[InventoryItemResponse])
async def list_inventory(
    warehouse_id: int | None = Query(default=None, gt=0),
    product_id: int | None = Query(default=None, gt=0),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[InventoryItemResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(InventoryItem)
        .where(InventoryItem.organization_id == organization_id)
        .order_by(InventoryItem.warehouse_id, InventoryItem.product_id)
    )
    if warehouse_id is not None:
        stmt = stmt.where(InventoryItem.warehouse_id == warehouse_id)
    if product_id is not None:
        stmt = stmt.where(InventoryItem.product_id == product_id)
    items = (await db.scalars(stmt)).all()
    return [InventoryItemResponse.model_validate(item) for item in items]


@router.get("/movements", response_model=list[InventoryMovementResponse])
async def list_inventory_movements(
    warehouse_id: int | None = Query(default=None, gt=0),
    product_id: int | None = Query(default=None, gt=0),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[InventoryMovementResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(InventoryMovement)
        .where(InventoryMovement.organization_id == organization_id)
        .order_by(InventoryMovement.id.desc())
    )
    if warehouse_id is not None:
        stmt = stmt.where(InventoryMovement.warehouse_id == warehouse_id)
    if product_id is not None:
        stmt = stmt.where(InventoryMovement.product_id == product_id)
    movements = (await db.scalars(stmt)).all()
    return [InventoryMovementResponse.model_validate(movement) for movement in movements]


@router.get("/reservations", response_model=list[InventoryReservationResponse])
async def list_inventory_reservations(
    warehouse_id: int | None = Query(default=None, gt=0),
    product_id: int | None = Query(default=None, gt=0),
    status_filter: ReservationStatus | None = Query(default=None, alias="status"),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[InventoryReservationResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(InventoryReservation)
        .where(InventoryReservation.organization_id == organization_id)
        .order_by(InventoryReservation.id.desc())
    )
    if warehouse_id is not None:
        stmt = stmt.where(InventoryReservation.warehouse_id == warehouse_id)
    if product_id is not None:
        stmt = stmt.where(InventoryReservation.product_id == product_id)
    if status_filter is not None:
        stmt = stmt.where(InventoryReservation.status == status_filter.value)
    reservations = (await db.scalars(stmt)).all()
    return [InventoryReservationResponse.model_validate(res) for res in reservations]


@router.post("/adjust", response_model=InventoryItemResponse)
async def adjust_stock(
    request: InventoryAdjustRequest,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> InventoryItemResponse:
    organization_id = require_organization_id(principal)
    item = await adjust_inventory(
        db,
        organization_id=organization_id,
        warehouse_id=request.warehouse_id,
        product_id=request.product_id,
        quantity_delta=request.quantity_delta,
        reason=request.reason,
        reference_id=request.reference_id,
        actor=principal,
    )
    return InventoryItemResponse.model_validate(item)


@router.post("/reserve", response_model=InventoryReservationResponse, status_code=status.HTTP_201_CREATED)
async def reserve_stock(
    request: InventoryReserveRequest,
    principal: Principal = Depends(require_roles(*RESERVATION_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> InventoryReservationResponse:
    organization_id = require_organization_id(principal)
    reservation = await reserve_inventory(
        db,
        organization_id=organization_id,
        warehouse_id=request.warehouse_id,
        product_id=request.product_id,
        quantity=request.quantity,
        reservation_key=request.reservation_key,
        reason=request.reason,
        actor=principal,
    )
    return InventoryReservationResponse.model_validate(reservation)


@router.post("/reservations/{reservation_id}/release", response_model=InventoryReservationResponse)
async def release_stock_reservation(
    reservation_id: int,
    request: InventoryReleaseRequest | None = None,
    principal: Principal = Depends(require_roles(*RESERVATION_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> InventoryReservationResponse:
    organization_id = require_organization_id(principal)
    reservation = await release_reservation(
        db,
        organization_id=organization_id,
        reservation_id=reservation_id,
        reason=request.reason if request is not None else None,
        actor=principal,
    )
    return InventoryReservationResponse.model_validate(reservation)
