from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import UserRole, Warehouse, WarehouseDeliveryRegion, WarehouseStatus
from app.schemas import WarehouseCreate, WarehouseRegionsUpdate, WarehouseResponse, WarehouseUpdate

router = APIRouter(prefix="/warehouses", tags=["warehouses"])

MANAGER_ROLES = (
    UserRole.SUPER_ADMIN.value,
    UserRole.ORGANIZATION_ADMIN.value,
    UserRole.WAREHOUSE_MANAGER.value,
)


def _to_response(warehouse: Warehouse) -> WarehouseResponse:
    return WarehouseResponse(
        id=warehouse.id,
        organization_id=warehouse.organization_id,
        code=warehouse.code,
        name=warehouse.name,
        status=warehouse.status,
        priority=warehouse.priority,
        delivery_regions=sorted(region.region_code for region in warehouse.delivery_regions),
        created_at=warehouse.created_at,
    )


def _sync_delivery_regions(warehouse: Warehouse, organization_id: int, region_codes: list[str]) -> None:
    desired = set(region_codes)
    warehouse.delivery_regions[:] = [
        region for region in warehouse.delivery_regions if region.region_code in desired
    ]
    existing_codes = {region.region_code for region in warehouse.delivery_regions}
    for code in region_codes:
        if code not in existing_codes:
            warehouse.delivery_regions.append(
                WarehouseDeliveryRegion(organization_id=organization_id, region_code=code)
            )


async def _get_warehouse(db: AsyncSession, organization_id: int, warehouse_id: int) -> Warehouse:
    warehouse = await db.scalar(
        select(Warehouse)
        .options(selectinload(Warehouse.delivery_regions))
        .where(Warehouse.id == warehouse_id, Warehouse.organization_id == organization_id)
    )
    if warehouse is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Warehouse not found")
    return warehouse


@router.post("", response_model=WarehouseResponse, status_code=status.HTTP_201_CREATED)
async def create_warehouse(
    request: WarehouseCreate,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> WarehouseResponse:
    organization_id = require_organization_id(principal)
    warehouse = Warehouse(
        organization_id=organization_id,
        code=request.code.strip().upper(),
        name=request.name.strip(),
        status=request.status.value,
        priority=request.priority,
    )
    _sync_delivery_regions(warehouse, organization_id, request.delivery_regions)
    db.add(warehouse)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Warehouse code already exists") from exc

    created = await _get_warehouse(db, organization_id, warehouse.id)
    return _to_response(created)


@router.get("", response_model=list[WarehouseResponse])
async def list_warehouses(
    status_filter: WarehouseStatus | None = Query(default=None, alias="status"),
    region_code: str | None = Query(default=None),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[WarehouseResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(Warehouse)
        .options(selectinload(Warehouse.delivery_regions))
        .where(Warehouse.organization_id == organization_id)
        .order_by(Warehouse.priority, Warehouse.id)
    )
    if status_filter is not None:
        stmt = stmt.where(Warehouse.status == status_filter.value)
    if region_code is not None:
        normalized_region = region_code.strip().upper()
        stmt = stmt.where(
            Warehouse.delivery_regions.any(WarehouseDeliveryRegion.region_code == normalized_region)
        )
    warehouses = (await db.scalars(stmt)).all()
    return [_to_response(warehouse) for warehouse in warehouses]


@router.get("/{warehouse_id}", response_model=WarehouseResponse)
async def get_warehouse(
    warehouse_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> WarehouseResponse:
    organization_id = require_organization_id(principal)
    warehouse = await _get_warehouse(db, organization_id, warehouse_id)
    return _to_response(warehouse)


@router.patch("/{warehouse_id}", response_model=WarehouseResponse)
async def update_warehouse(
    warehouse_id: int,
    request: WarehouseUpdate,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> WarehouseResponse:
    organization_id = require_organization_id(principal)
    warehouse = await _get_warehouse(db, organization_id, warehouse_id)

    if request.name is not None:
        warehouse.name = request.name.strip()
    if request.status is not None:
        warehouse.status = request.status.value
    if request.priority is not None:
        warehouse.priority = request.priority
    if request.delivery_regions is not None:
        _sync_delivery_regions(warehouse, organization_id, request.delivery_regions)

    await db.commit()
    updated = await _get_warehouse(db, organization_id, warehouse.id)
    return _to_response(updated)


@router.put("/{warehouse_id}/regions", response_model=WarehouseResponse)
async def replace_warehouse_regions(
    warehouse_id: int,
    request: WarehouseRegionsUpdate,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> WarehouseResponse:
    organization_id = require_organization_id(principal)
    warehouse = await _get_warehouse(db, organization_id, warehouse_id)
    _sync_delivery_regions(warehouse, organization_id, request.delivery_regions)
    await db.commit()
    updated = await _get_warehouse(db, organization_id, warehouse.id)
    return _to_response(updated)


@router.delete("/{warehouse_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_warehouse(
    warehouse_id: int,
    principal: Principal = Depends(require_roles(*MANAGER_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    organization_id = require_organization_id(principal)
    warehouse = await _get_warehouse(db, organization_id, warehouse_id)
    await db.delete(warehouse)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
