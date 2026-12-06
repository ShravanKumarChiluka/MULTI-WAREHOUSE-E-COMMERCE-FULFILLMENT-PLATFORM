from datetime import datetime, timedelta, timezone
import hashlib
import json
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.dependencies import Principal
from app.models import (
    IdempotencyRecord,
    InventoryItem,
    InventoryReservation,
    Order,
    OrderAllocation,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    Product,
    ReservationStatus,
    Warehouse,
    WarehouseDeliveryRegion,
    WarehouseStatus,
)
from app.schemas import OrderCreate
from app.services.inventory import release_reservation, reserve_inventory
from app.services.outbox import enqueue_outbox_event

ALLOWED_ORDER_TRANSITIONS: dict[str, set[str]] = {
    OrderStatus.PENDING.value: {
        OrderStatus.ALLOCATED.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.FAILED.value,
    },
    OrderStatus.ALLOCATED.value: {
        OrderStatus.PAYMENT_PENDING.value,
        OrderStatus.PAID.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.FAILED.value,
    },
    OrderStatus.PAYMENT_PENDING.value: {
        OrderStatus.PAID.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.FAILED.value,
    },
    OrderStatus.PAID.value: {
        OrderStatus.SHIPPED.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.FAILED.value,
    },
    OrderStatus.SHIPPED.value: {
        OrderStatus.DELIVERED.value,
    },
    OrderStatus.DELIVERED.value: set(),
    OrderStatus.CANCELLED.value: set(),
    OrderStatus.FAILED.value: set(),
}


def compute_order_request_hash(request: OrderCreate) -> str:
    canonical = {
        "external_reference": request.external_reference,
        "delivery_region": request.delivery_region,
        "items": [
            {"product_id": item.product_id, "quantity": item.quantity}
            for item in sorted(request.items, key=lambda item: item.product_id)
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def get_order_for_org(db: AsyncSession, organization_id: int, order_id: int) -> Order:
    order = await db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.allocations),
            selectinload(Order.status_history),
        )
        .execution_options(populate_existing=True)
        .where(Order.id == order_id, Order.organization_id == organization_id)
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return order


async def transition_order_status(
    db: AsyncSession,
    *,
    order: Order,
    to_status: str,
    reason: str | None,
    actor: Principal,
    commit: bool = True,
    emit_outbox: bool = True,
    correlation_id: str | None = None,
) -> Order:
    """Centralized order state machine validating transitions and logging history."""
    current_status = order.status
    allowed = ALLOWED_ORDER_TRANSITIONS.get(current_status, set())
    if to_status not in allowed:
        if commit:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invalid order transition from '{current_status}' to '{to_status}'",
        )

    if to_status in (OrderStatus.CANCELLED.value, OrderStatus.FAILED.value):
        allocations = (
            await db.scalars(
                select(OrderAllocation)
                .where(
                    OrderAllocation.order_id == order.id,
                    OrderAllocation.organization_id == order.organization_id,
                )
                .order_by(OrderAllocation.id)
            )
        ).all()
        for allocation in allocations:
            reservation = await db.get(InventoryReservation, allocation.reservation_id)
            if reservation is not None and reservation.status == ReservationStatus.ACTIVE.value:
                await release_reservation(
                    db,
                    organization_id=order.organization_id,
                    reservation_id=allocation.reservation_id,
                    reason=reason or f"order_{to_status}",
                    actor=actor,
                    commit=False,
                )

    previous_status = order.status
    order.status = to_status
    db.add(
        OrderStatusHistory(
            organization_id=order.organization_id,
            order_id=order.id,
            from_status=previous_status,
            to_status=to_status,
            reason=reason,
            actor_type=actor.subject_type,
            actor_id=actor.subject_id,
        )
    )
    if emit_outbox:
        enqueue_outbox_event(
            db,
            organization_id=order.organization_id,
            event_type=f"order.{to_status}",
            aggregate_type="order",
            aggregate_id=str(order.id),
            correlation_id=correlation_id or str(uuid4()),
            payload={
                "order_id": order.id,
                "order_number": order.order_number,
                "from_status": previous_status,
                "to_status": to_status,
                "reason": reason,
            },
        )
    if commit:
        await db.commit()
        return await get_order_for_org(db, order.organization_id, order.id)
    await db.flush()
    return order


async def create_order_with_allocation(
    db: AsyncSession,
    *,
    organization_id: int,
    idempotency_key: str,
    request: OrderCreate,
    actor: Principal,
    correlation_id: str | None = None,
) -> tuple[Order, bool]:
    """Ingest an order idempotently and deterministically allocate stock across eligible warehouses.

    Returns (order, created) where created=False indicates an idempotent replay.
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"order_create:{organization_id}:{idempotency_key}"},
    )
    request_hash = compute_order_request_hash(request)
    existing_record = await db.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.organization_id == organization_id,
            IdempotencyRecord.scope == "order_create",
            IdempotencyRecord.idempotency_key == idempotency_key,
        )
    )
    if existing_record is not None:
        if existing_record.request_hash != request_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency key already used with a different request payload",
            )
        return await get_order_for_org(db, organization_id, existing_record.order_id), False

    requested_product_ids = sorted(item.product_id for item in request.items)
    products = (
        await db.scalars(
            select(Product).where(
                Product.organization_id == organization_id,
                Product.id.in_(requested_product_ids),
            )
        )
    ).all()
    products_by_id = {product.id: product for product in products}
    for product_id in requested_product_ids:
        product = products_by_id.get(product_id)
        if product is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Product {product_id} not found")
        if not product.is_active:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Product {product_id} is inactive")

    eligible_warehouses = (
        await db.scalars(
            select(Warehouse)
            .where(
                Warehouse.organization_id == organization_id,
                Warehouse.status == WarehouseStatus.ACTIVE.value,
                Warehouse.delivery_regions.any(WarehouseDeliveryRegion.region_code == request.delivery_region),
            )
            .order_by(Warehouse.priority.asc(), Warehouse.id.asc())
        )
    ).all()
    if not eligible_warehouses:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No active warehouse serves delivery region '{request.delivery_region}'",
        )

    eligible_warehouse_ids = [warehouse.id for warehouse in eligible_warehouses]
    locked_inventory = (
        await db.scalars(
            select(InventoryItem)
            .where(
                InventoryItem.organization_id == organization_id,
                InventoryItem.warehouse_id.in_(eligible_warehouse_ids),
                InventoryItem.product_id.in_(requested_product_ids),
            )
            .order_by(InventoryItem.warehouse_id.asc(), InventoryItem.product_id.asc())
            .with_for_update()
        )
    ).all()
    inventory_by_key = {(item.warehouse_id, item.product_id): item for item in locked_inventory}

    order = Order(
        organization_id=organization_id,
        order_number=f"ORD-{uuid4().hex[:12].upper()}",
        external_reference=request.external_reference,
        delivery_region=request.delivery_region,
        status=OrderStatus.PENDING.value,
        idempotency_key=idempotency_key,
        created_by_type=actor.subject_type,
        created_by_id=actor.subject_id,
    )
    db.add(order)
    await db.flush()

    db.add(
        OrderStatusHistory(
            organization_id=organization_id,
            order_id=order.id,
            from_status=None,
            to_status=OrderStatus.PENDING.value,
            reason="order_created",
            actor_type=actor.subject_type,
            actor_id=actor.subject_id,
        )
    )

    reservation_expires_at = datetime.now(timezone.utc) + timedelta(
        seconds=get_settings().reservation_ttl_seconds
    )
    created_allocations: list[OrderAllocation] = []
    sorted_items = sorted(request.items, key=lambda item: item.product_id)
    for req_item in sorted_items:
        order_item = OrderItem(
            organization_id=organization_id,
            order_id=order.id,
            product_id=req_item.product_id,
            quantity=req_item.quantity,
        )
        db.add(order_item)
        await db.flush()

        remaining = req_item.quantity
        for warehouse in eligible_warehouses:
            if remaining <= 0:
                break
            inv_item = inventory_by_key.get((warehouse.id, req_item.product_id))
            available = (inv_item.on_hand - inv_item.reserved) if inv_item is not None else 0
            if available <= 0:
                continue

            take = min(remaining, available)
            reservation = await reserve_inventory(
                db,
                organization_id=organization_id,
                warehouse_id=warehouse.id,
                product_id=req_item.product_id,
                quantity=take,
                reservation_key=f"order:{order.id}:item:{order_item.id}",
                reason=f"order {order.order_number} allocation",
                actor=actor,
                expires_at=reservation_expires_at,
                commit=False,
            )
            allocation = OrderAllocation(
                organization_id=organization_id,
                order_id=order.id,
                order_item_id=order_item.id,
                warehouse_id=warehouse.id,
                product_id=req_item.product_id,
                reservation_id=reservation.id,
                quantity=take,
            )
            db.add(allocation)
            created_allocations.append(allocation)
            remaining -= take

        if remaining > 0:
            await db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Insufficient stock across eligible warehouses for product {req_item.product_id}",
            )

    await transition_order_status(
        db,
        order=order,
        to_status=OrderStatus.ALLOCATED.value,
        reason="inventory_allocated",
        actor=actor,
        commit=False,
        emit_outbox=False,
    )

    db.add(
        IdempotencyRecord(
            organization_id=organization_id,
            scope="order_create",
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            order_id=order.id,
        )
    )
    enqueue_outbox_event(
        db,
        organization_id=organization_id,
        event_type="order.allocated",
        aggregate_type="order",
        aggregate_id=str(order.id),
        correlation_id=correlation_id or str(uuid4()),
        payload={
            "order_id": order.id,
            "order_number": order.order_number,
            "delivery_region": order.delivery_region,
            "status": order.status,
            "allocations": [
                {
                    "warehouse_id": allocation.warehouse_id,
                    "product_id": allocation.product_id,
                    "quantity": allocation.quantity,
                    "reservation_id": allocation.reservation_id,
                }
                for allocation in created_allocations
            ],
        },
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        concurrent_record = await db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.organization_id == organization_id,
                IdempotencyRecord.scope == "order_create",
                IdempotencyRecord.idempotency_key == idempotency_key,
            )
        )
        if concurrent_record is not None:
            if concurrent_record.request_hash != request_hash:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key already used with a different request payload",
                ) from exc
            return await get_order_for_org(db, organization_id, concurrent_record.order_id), False
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Order creation conflict") from exc

    return await get_order_for_org(db, organization_id, order.id), True
