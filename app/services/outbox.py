from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from aio_pika.abc import AbstractExchange
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.messaging.rabbitmq import publish_persistent_message
from app.models import OutboxEvent, OutboxStatus
from app.schemas import EventEnvelope


def enqueue_outbox_event(
    db: AsyncSession,
    *,
    organization_id: int,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    correlation_id: str,
    payload: dict[str, Any],
    routing_key: str | None = None,
    event_version: int = 1,
) -> OutboxEvent:
    """Create a pending outbox row inside the caller's active database transaction."""
    event_id = str(uuid4())
    envelope = EventEnvelope(
        event_id=event_id,
        event_type=event_type,
        event_version=event_version,
        occurred_at=datetime.now(timezone.utc),
        correlation_id=correlation_id,
        organization_id=organization_id,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=payload,
    )
    outbox = OutboxEvent(
        organization_id=organization_id,
        event_id=event_id,
        event_type=event_type,
        event_version=event_version,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        correlation_id=correlation_id,
        routing_key=routing_key or event_type,
        payload=envelope.model_dump(mode="json"),
        status=OutboxStatus.PENDING.value,
    )
    db.add(outbox)
    return outbox


async def publish_pending_outbox_batch(
    session_factory: async_sessionmaker[AsyncSession],
    exchange: AbstractExchange,
    *,
    batch_size: int = 50,
) -> int:
    """Publish pending outbox rows to RabbitMQ using SKIP LOCKED for safe concurrency."""
    published_count = 0
    async with session_factory() as db:
        events = (
            await db.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.status == OutboxStatus.PENDING.value)
                .order_by(OutboxEvent.id.asc())
                .limit(batch_size)
                .with_for_update(skip_locked=True)
            )
        ).all()

        if not events:
            return 0

        for event in events:
            envelope = EventEnvelope.model_validate(event.payload)
            try:
                await publish_persistent_message(
                    exchange,
                    body=envelope.model_dump_json().encode("utf-8"),
                    routing_key=event.routing_key,
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    headers={
                        "x-attempt": 1,
                        "x-event-version": event.event_version,
                        "x-event-type": event.event_type,
                    },
                )
            except Exception as exc:
                event.publish_attempts += 1
                event.last_error = str(exc)[:1000]
                continue

            event.publish_attempts += 1
            event.status = OutboxStatus.PUBLISHED.value
            event.published_at = datetime.now(timezone.utc)
            event.last_error = None
            published_count += 1

        await db.commit()
    return published_count
