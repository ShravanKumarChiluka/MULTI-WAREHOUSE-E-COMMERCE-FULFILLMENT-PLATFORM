from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.dependencies import Principal
from app.models import (
    InventoryReservation,
    Order,
    OrderAllocation,
    OrderStatus,
    Payment,
    PaymentStatus,
    ReservationStatus,
    Shipment,
    ShipmentStatus,
)
from app.services.inventory import release_reservation
from app.services.orders import transition_order_status
from app.services.providers import fake_charge_payment, fake_create_shipment


async def execute_order_payment(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    organization_id: int,
    order_id: int,
    outcome: str | None,
    actor: Principal,
    correlation_id: str | None = None,
) -> Payment:
    """Charge payment via fake provider outside DB transactions, then record result and transition state."""
    async with session_factory() as db:
        order = await db.scalar(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.id == order_id, Order.organization_id == organization_id)
        )
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if order.status not in (OrderStatus.ALLOCATED.value, OrderStatus.PAYMENT_PENDING.value):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order in status '{order.status}' cannot be charged",
            )
        order_number = order.order_number
        external_reference = order.external_reference
        amount_cents = sum(item.quantity for item in order.items) * 1000

    # External provider call executes strictly with NO database transaction held open.
    result = await fake_charge_payment(
        order_number=order_number,
        amount_cents=amount_cents,
        external_reference=external_reference,
        outcome=outcome,
    )

    corr_id = correlation_id or str(uuid4())
    async with session_factory() as db:
        order = await db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.organization_id == organization_id)
            .with_for_update()
        )
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if order.status not in (OrderStatus.ALLOCATED.value, OrderStatus.PAYMENT_PENDING.value):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order transitioned to '{order.status}' during payment",
            )

        stmt = (
            pg_insert(Payment)
            .values(
                organization_id=organization_id,
                order_id=order.id,
                provider="fake_pay",
                provider_reference=result.provider_reference,
                amount_cents=amount_cents,
                currency="USD",
                status=result.status,
                failure_reason=result.failure_reason,
            )
            .on_conflict_do_update(
                constraint="uq_payments_order_id",
                set_={
                    "provider_reference": result.provider_reference,
                    "status": result.status,
                    "failure_reason": result.failure_reason,
                },
            )
        )
        await db.execute(stmt)

        if result.status == PaymentStatus.SUCCEEDED.value:
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.PAID.value,
                reason=f"payment_succeeded:{result.provider_reference}",
                actor=actor,
                commit=False,
                correlation_id=corr_id,
            )
        elif result.status == PaymentStatus.FAILED.value:
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.FAILED.value,
                reason=result.failure_reason or "payment_failed",
                actor=actor,
                commit=False,
                correlation_id=corr_id,
            )
        elif result.status == PaymentStatus.DELAYED.value and order.status == OrderStatus.ALLOCATED.value:
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.PAYMENT_PENDING.value,
                reason="payment_delayed_awaiting_webhook",
                actor=actor,
                commit=False,
                correlation_id=corr_id,
            )

        await db.commit()
        payment = await db.scalar(
            select(Payment).where(Payment.order_id == order.id, Payment.organization_id == organization_id)
        )
        assert payment is not None
        return payment


async def execute_order_shipment(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    organization_id: int,
    order_id: int,
    outcome: str | None,
    actor: Principal,
    correlation_id: str | None = None,
) -> Shipment:
    """Create shipment via fake provider outside DB transactions, then record result and transition state."""
    async with session_factory() as db:
        order = await db.scalar(
            select(Order).where(Order.id == order_id, Order.organization_id == organization_id)
        )
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if order.status != OrderStatus.PAID.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order in status '{order.status}' cannot be shipped",
            )
        order_number = order.order_number
        delivery_region = order.delivery_region
        external_reference = order.external_reference

    # External provider call executes strictly with NO database transaction held open.
    result = await fake_create_shipment(
        order_number=order_number,
        delivery_region=delivery_region,
        external_reference=external_reference,
        outcome=outcome,
    )

    corr_id = correlation_id or str(uuid4())
    async with session_factory() as db:
        order = await db.scalar(
            select(Order)
            .where(Order.id == order_id, Order.organization_id == organization_id)
            .with_for_update()
        )
        if order is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
        if order.status != OrderStatus.PAID.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Order transitioned to '{order.status}' during shipment creation",
            )

        stmt = (
            pg_insert(Shipment)
            .values(
                organization_id=organization_id,
                order_id=order.id,
                provider="fake_ship",
                tracking_number=result.tracking_number,
                status=result.status,
                failure_reason=result.failure_reason,
            )
            .on_conflict_do_update(
                constraint="uq_shipments_order_id",
                set_={
                    "tracking_number": result.tracking_number,
                    "status": result.status,
                    "failure_reason": result.failure_reason,
                },
            )
        )
        await db.execute(stmt)

        if result.status == ShipmentStatus.DISPATCHED.value:
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.SHIPPED.value,
                reason=f"shipment_dispatched:{result.tracking_number}",
                actor=actor,
                commit=False,
                correlation_id=corr_id,
            )
        elif result.status == ShipmentStatus.FAILED.value:
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.FAILED.value,
                reason=result.failure_reason or "shipment_failed",
                actor=actor,
                commit=False,
                correlation_id=corr_id,
            )

        await db.commit()
        shipment = await db.scalar(
            select(Shipment).where(Shipment.order_id == order.id, Shipment.organization_id == organization_id)
        )
        assert shipment is not None
        return shipment


async def expire_stale_reservations(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    organization_id: int | None = None,
) -> list[int]:
    """Expire stale active reservations and compensate uncompleted orders atomically."""
    cutoff = now or datetime.now(timezone.utc)
    stmt = (
        select(InventoryReservation)
        .where(
            InventoryReservation.status == ReservationStatus.ACTIVE.value,
            InventoryReservation.expires_at.is_not(None),
            InventoryReservation.expires_at <= cutoff,
        )
        .order_by(InventoryReservation.id.asc())
        .with_for_update(skip_locked=True)
    )
    if organization_id is not None:
        stmt = stmt.where(InventoryReservation.organization_id == organization_id)

    expired_reservations = (await db.scalars(stmt)).all()
    if not expired_reservations:
        return []

    system_actor = Principal(
        subject_type="system",
        subject_id=0,
        organization_id=organization_id,
        role="system_expiry",
        email=None,
    )
    expired_ids: list[int] = []
    affected_order_ids: set[int] = set()

    for reservation in expired_reservations:
        await release_reservation(
            db,
            organization_id=reservation.organization_id,
            reservation_id=reservation.id,
            reason="reservation_expired",
            actor=system_actor,
            target_status=ReservationStatus.EXPIRED.value,
            commit=False,
        )
        expired_ids.append(reservation.id)
        alloc = await db.scalar(
            select(OrderAllocation).where(OrderAllocation.reservation_id == reservation.id)
        )
        if alloc is not None:
            affected_order_ids.add(alloc.order_id)

    if affected_order_ids:
        orders = (
            await db.scalars(
                select(Order)
                .where(Order.id.in_(sorted(affected_order_ids)))
                .order_by(Order.id.asc())
                .with_for_update()
            )
        ).all()
        for order in orders:
            if order.status in (
                OrderStatus.PENDING.value,
                OrderStatus.ALLOCATED.value,
                OrderStatus.PAYMENT_PENDING.value,
            ):
                await transition_order_status(
                    db,
                    order=order,
                    to_status=OrderStatus.CANCELLED.value,
                    reason="reservation_expired",
                    actor=system_actor,
                    commit=False,
                )

    await db.commit()
    return expired_ids
