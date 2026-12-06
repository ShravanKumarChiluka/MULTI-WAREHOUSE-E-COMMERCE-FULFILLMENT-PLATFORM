import hashlib
import hmac
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import Principal
from app.models import (
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Shipment,
    ShipmentStatus,
    WebhookEvent,
    WebhookStatus,
)
from app.schemas import WebhookPayload, WebhookResponse
from app.services.orders import transition_order_status


def compute_webhook_signature(raw_body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(raw_body: bytes, signature_header: str | None, secret: str) -> bool:
    if not signature_header:
        return False
    provided = signature_header.strip()
    if provided.startswith("sha256="):
        provided = provided[len("sha256=") :]
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided.lower(), expected.lower())


async def process_provider_webhook(
    db: AsyncSession,
    *,
    provider: str,
    payload: WebhookPayload,
    correlation_id: str | None = None,
) -> WebhookResponse:
    """Process an HMAC-verified provider webhook with duplicate and out-of-order protection."""
    order = await db.scalar(
        select(Order).where(Order.id == payload.order_id).with_for_update()
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    inserted_id = await db.scalar(
        pg_insert(WebhookEvent)
        .values(
            organization_id=order.organization_id,
            provider=provider,
            webhook_event_id=payload.webhook_event_id,
            event_type=payload.event_type,
            order_id=order.id,
            payload=payload.model_dump(mode="json"),
            status=WebhookStatus.PROCESSED.value,
        )
        .on_conflict_do_nothing(constraint="uq_webhook_events_provider_event_id")
        .returning(WebhookEvent.id)
    )
    if inserted_id is None:
        await db.commit()
        return WebhookResponse(
            status="duplicate",
            webhook_event_id=payload.webhook_event_id,
            order_id=order.id,
            order_status=order.status,
        )

    webhook_row = await db.get(WebhookEvent, inserted_id)
    assert webhook_row is not None

    webhook_actor = Principal(
        subject_type="webhook",
        subject_id=0,
        organization_id=order.organization_id,
        role=f"webhook_{provider}",
        email=None,
    )
    corr_id = correlation_id or str(uuid4())
    applied = False

    if payload.event_type == "payment.succeeded":
        if order.status in (OrderStatus.ALLOCATED.value, OrderStatus.PAYMENT_PENDING.value):
            await db.execute(
                pg_insert(Payment)
                .values(
                    organization_id=order.organization_id,
                    order_id=order.id,
                    provider="fake_pay",
                    provider_reference=payload.provider_reference or f"pay-{order.order_number.lower()}",
                    amount_cents=1000,
                    currency="USD",
                    status=PaymentStatus.SUCCEEDED.value,
                    failure_reason=None,
                )
                .on_conflict_do_update(
                    constraint="uq_payments_order_id",
                    set_={
                        "provider_reference": payload.provider_reference or f"pay-{order.order_number.lower()}",
                        "status": PaymentStatus.SUCCEEDED.value,
                        "failure_reason": None,
                    },
                )
            )
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.PAID.value,
                reason=f"webhook:{payload.webhook_event_id}",
                actor=webhook_actor,
                commit=False,
                correlation_id=corr_id,
            )
            applied = True
    elif payload.event_type == "payment.failed":
        if order.status in (OrderStatus.ALLOCATED.value, OrderStatus.PAYMENT_PENDING.value):
            await db.execute(
                pg_insert(Payment)
                .values(
                    organization_id=order.organization_id,
                    order_id=order.id,
                    provider="fake_pay",
                    provider_reference=payload.provider_reference or f"pay-{order.order_number.lower()}",
                    amount_cents=1000,
                    currency="USD",
                    status=PaymentStatus.FAILED.value,
                    failure_reason=payload.reason or "payment_failed_webhook",
                )
                .on_conflict_do_update(
                    constraint="uq_payments_order_id",
                    set_={
                        "status": PaymentStatus.FAILED.value,
                        "failure_reason": payload.reason or "payment_failed_webhook",
                    },
                )
            )
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.FAILED.value,
                reason=payload.reason or f"webhook:{payload.webhook_event_id}",
                actor=webhook_actor,
                commit=False,
                correlation_id=corr_id,
            )
            applied = True
    elif payload.event_type == "shipment.dispatched":
        if order.status == OrderStatus.PAID.value:
            await db.execute(
                pg_insert(Shipment)
                .values(
                    organization_id=order.organization_id,
                    order_id=order.id,
                    provider="fake_ship",
                    tracking_number=payload.provider_reference or f"TRK-{order.order_number}",
                    status=ShipmentStatus.DISPATCHED.value,
                    failure_reason=None,
                )
                .on_conflict_do_update(
                    constraint="uq_shipments_order_id",
                    set_={
                        "tracking_number": payload.provider_reference or f"TRK-{order.order_number}",
                        "status": ShipmentStatus.DISPATCHED.value,
                        "failure_reason": None,
                    },
                )
            )
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.SHIPPED.value,
                reason=f"webhook:{payload.webhook_event_id}",
                actor=webhook_actor,
                commit=False,
                correlation_id=corr_id,
            )
            applied = True
    elif payload.event_type == "shipment.delivered":
        if order.status == OrderStatus.SHIPPED.value:
            await db.execute(
                pg_insert(Shipment)
                .values(
                    organization_id=order.organization_id,
                    order_id=order.id,
                    provider="fake_ship",
                    tracking_number=payload.provider_reference or f"TRK-{order.order_number}",
                    status=ShipmentStatus.DELIVERED.value,
                    failure_reason=None,
                )
                .on_conflict_do_update(
                    constraint="uq_shipments_order_id",
                    set_={
                        "status": ShipmentStatus.DELIVERED.value,
                        "failure_reason": None,
                    },
                )
            )
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.DELIVERED.value,
                reason=f"webhook:{payload.webhook_event_id}",
                actor=webhook_actor,
                commit=False,
                correlation_id=corr_id,
            )
            applied = True
    elif payload.event_type == "shipment.failed":
        if order.status == OrderStatus.PAID.value:
            await db.execute(
                pg_insert(Shipment)
                .values(
                    organization_id=order.organization_id,
                    order_id=order.id,
                    provider="fake_ship",
                    tracking_number=payload.provider_reference or f"TRK-{order.order_number}",
                    status=ShipmentStatus.FAILED.value,
                    failure_reason=payload.reason or "shipment_failed_webhook",
                )
                .on_conflict_do_update(
                    constraint="uq_shipments_order_id",
                    set_={
                        "status": ShipmentStatus.FAILED.value,
                        "failure_reason": payload.reason or "shipment_failed_webhook",
                    },
                )
            )
            await transition_order_status(
                db,
                order=order,
                to_status=OrderStatus.FAILED.value,
                reason=payload.reason or f"webhook:{payload.webhook_event_id}",
                actor=webhook_actor,
                commit=False,
                correlation_id=corr_id,
            )
            applied = True

    if not applied:
        webhook_row.status = WebhookStatus.IGNORED_OUT_OF_ORDER.value

    await db.commit()
    return WebhookResponse(
        status=webhook_row.status,
        webhook_event_id=payload.webhook_event_id,
        order_id=order.id,
        order_status=order.status,
    )
