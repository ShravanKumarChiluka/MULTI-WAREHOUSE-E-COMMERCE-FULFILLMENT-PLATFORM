from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import Principal
from app.models import (
    InventoryItem,
    InventoryMovement,
    InventoryMovementType,
    InventoryReservation,
    Product,
    ReservationStatus,
    Warehouse,
    WarehouseStatus,
)


async def _get_org_warehouse(db: AsyncSession, organization_id: int, warehouse_id: int) -> Warehouse:
    warehouse = await db.scalar(
        select(Warehouse).where(Warehouse.id == warehouse_id, Warehouse.organization_id == organization_id)
    )
    if warehouse is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Warehouse not found")
    return warehouse


async def _get_org_product(db: AsyncSession, organization_id: int, product_id: int) -> Product:
    product = await db.scalar(
        select(Product).where(Product.id == product_id, Product.organization_id == organization_id)
    )
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


async def adjust_inventory(
    db: AsyncSession,
    *,
    organization_id: int,
    warehouse_id: int,
    product_id: int,
    quantity_delta: int,
    reason: str | None,
    reference_id: str | None,
    actor: Principal,
) -> InventoryItem:
    """Atomically adjust on-hand stock for an org's warehouse+product and record a movement."""
    await _get_org_warehouse(db, organization_id, warehouse_id)
    await _get_org_product(db, organization_id, product_id)

    await db.execute(
        pg_insert(InventoryItem)
        .values(
            organization_id=organization_id,
            warehouse_id=warehouse_id,
            product_id=product_id,
            on_hand=0,
            reserved=0,
        )
        .on_conflict_do_nothing(index_elements=["warehouse_id", "product_id"])
    )

    item = await db.scalar(
        select(InventoryItem)
        .where(
            InventoryItem.organization_id == organization_id,
            InventoryItem.warehouse_id == warehouse_id,
            InventoryItem.product_id == product_id,
        )
        .with_for_update()
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inventory item not found")

    new_on_hand = item.on_hand + quantity_delta
    if new_on_hand < 0 or new_on_hand < item.reserved:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Adjustment would make stock negative or below reserved quantity",
        )

    item.on_hand = new_on_hand
    db.add(
        InventoryMovement(
            organization_id=organization_id,
            inventory_item_id=item.id,
            warehouse_id=warehouse_id,
            product_id=product_id,
            movement_type=InventoryMovementType.ADJUSTMENT.value,
            on_hand_delta=quantity_delta,
            reserved_delta=0,
            on_hand_after=item.on_hand,
            reserved_after=item.reserved,
            reason=reason,
            reference_id=reference_id,
            actor_type=actor.subject_type,
            actor_id=actor.subject_id,
        )
    )
    await db.commit()
    await db.refresh(item)
    return item


async def reserve_inventory(
    db: AsyncSession,
    *,
    organization_id: int,
    warehouse_id: int,
    product_id: int,
    quantity: int,
    reservation_key: str | None,
    reason: str | None,
    actor: Principal,
    expires_at: datetime | None = None,
    commit: bool = True,
) -> InventoryReservation:
    """Atomically reserve available inventory using row-level locking and DB constraints."""
    warehouse = await _get_org_warehouse(db, organization_id, warehouse_id)
    if warehouse.status != WarehouseStatus.ACTIVE.value:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Warehouse is not active")

    product = await _get_org_product(db, organization_id, product_id)
    if not product.is_active:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Product is inactive")

    key = reservation_key or str(uuid4())
    existing = await db.scalar(
        select(InventoryReservation).where(
            InventoryReservation.organization_id == organization_id,
            InventoryReservation.reservation_key == key,
            InventoryReservation.warehouse_id == warehouse_id,
            InventoryReservation.product_id == product_id,
        )
    )
    if existing is not None:
        if existing.status == ReservationStatus.ACTIVE.value and existing.quantity == quantity:
            return existing
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Reservation key conflict")

    item = await db.scalar(
        select(InventoryItem)
        .where(
            InventoryItem.organization_id == organization_id,
            InventoryItem.warehouse_id == warehouse_id,
            InventoryItem.product_id == product_id,
        )
        .with_for_update()
    )
    if item is None or (item.on_hand - item.reserved) < quantity:
        if commit:
            await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Insufficient available inventory")

    item.reserved += quantity
    reservation = InventoryReservation(
        organization_id=organization_id,
        inventory_item_id=item.id,
        warehouse_id=warehouse_id,
        product_id=product_id,
        reservation_key=key,
        quantity=quantity,
        status=ReservationStatus.ACTIVE.value,
        expires_at=expires_at,
    )
    db.add(reservation)
    try:
        await db.flush()
    except IntegrityError as exc:
        if commit:
            await db.rollback()
            concurrent_existing = await db.scalar(
                select(InventoryReservation).where(
                    InventoryReservation.organization_id == organization_id,
                    InventoryReservation.reservation_key == key,
                    InventoryReservation.warehouse_id == warehouse_id,
                    InventoryReservation.product_id == product_id,
                )
            )
            if (
                concurrent_existing is not None
                and concurrent_existing.status == ReservationStatus.ACTIVE.value
                and concurrent_existing.quantity == quantity
            ):
                return concurrent_existing
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Reservation conflict") from exc

    db.add(
        InventoryMovement(
            organization_id=organization_id,
            inventory_item_id=item.id,
            warehouse_id=warehouse_id,
            product_id=product_id,
            movement_type=InventoryMovementType.RESERVE.value,
            on_hand_delta=0,
            reserved_delta=quantity,
            on_hand_after=item.on_hand,
            reserved_after=item.reserved,
            reason=reason,
            reference_id=key,
            actor_type=actor.subject_type,
            actor_id=actor.subject_id,
        )
    )
    if commit:
        await db.commit()
        await db.refresh(reservation)
    else:
        await db.flush()
    return reservation


async def release_reservation(
    db: AsyncSession,
    *,
    organization_id: int,
    reservation_id: int,
    reason: str | None,
    actor: Principal,
    target_status: str = ReservationStatus.RELEASED.value,
    commit: bool = True,
) -> InventoryReservation:
    """Atomically release an active inventory reservation and record a release movement."""
    reservation = await db.scalar(
        select(InventoryReservation)
        .where(
            InventoryReservation.id == reservation_id,
            InventoryReservation.organization_id == organization_id,
        )
        .with_for_update()
    )
    if reservation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reservation not found")
    if reservation.status != ReservationStatus.ACTIVE.value:
        if commit:
            await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Reservation is already released")

    item = await db.scalar(
        select(InventoryItem)
        .where(
            InventoryItem.id == reservation.inventory_item_id,
            InventoryItem.organization_id == organization_id,
        )
        .with_for_update()
    )
    if item is None or item.reserved < reservation.quantity:
        if commit:
            await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Invalid reserved balance")

    item.reserved -= reservation.quantity
    reservation.status = target_status
    reservation.released_at = datetime.now(timezone.utc)
    db.add(
        InventoryMovement(
            organization_id=organization_id,
            inventory_item_id=item.id,
            warehouse_id=reservation.warehouse_id,
            product_id=reservation.product_id,
            movement_type=InventoryMovementType.RELEASE.value,
            on_hand_delta=0,
            reserved_delta=-reservation.quantity,
            on_hand_after=item.on_hand,
            reserved_after=item.reserved,
            reason=reason,
            reference_id=reservation.reservation_key,
            actor_type=actor.subject_type,
            actor_id=actor.subject_id,
        )
    )
    if commit:
        await db.commit()
        await db.refresh(reservation)
    else:
        await db.flush()
    return reservation
