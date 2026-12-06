import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable

import aio_pika
from aio_pika.abc import AbstractIncomingMessage
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db import AsyncSessionLocal
from app.dependencies import Principal
from app.messaging.rabbitmq import (
    RabbitMQTopology,
    declare_rabbitmq_topology,
    publish_persistent_message,
)
from app.models import FailedJob, FailedJobStatus, OrderStatus, ProcessedEvent
from app.observability import configure_logging, correlation_id_ctx
from app.schemas import EventEnvelope
from app.services.fulfillment import expire_stale_reservations
from app.services.orders import get_order_for_org, transition_order_status
from app.services.outbox import publish_pending_outbox_batch

logger = logging.getLogger(__name__)

CONSUMER_NAME = "order_fulfillment_worker"
EventHandler = Callable[[AsyncSession, EventEnvelope], Awaitable[None]]
CrashHook = Callable[[], Awaitable[None] | None]


class SimulatedWorkerCrash(BaseException):
    """Deterministic worker crash exception bypassing retry/DLQ so broker redelivers unacked messages."""


async def _invoke_hook(hook: CrashHook | None) -> None:
    if hook is None:
        return
    result = hook()
    if inspect.isawaitable(result):
        await result


def calculate_backoff_ms(attempt: int, base_delay_ms: int) -> int:
    return max(50, base_delay_ms * (2 ** max(0, attempt - 1)))


async def handle_order_event_payload(db: AsyncSession, envelope: EventEnvelope) -> None:
    """Default M5 domain handler advancing newly allocated orders to payment_pending."""
    if envelope.event_type != "order.allocated":
        return

    order_id = int(envelope.payload["order_id"])
    order = await get_order_for_org(db, envelope.organization_id, order_id)
    if order.status != OrderStatus.ALLOCATED.value:
        return

    worker_actor = Principal(
        subject_type="worker",
        subject_id=0,
        organization_id=envelope.organization_id,
        role="system_worker",
        email=None,
    )
    await transition_order_status(
        db,
        order=order,
        to_status=OrderStatus.PAYMENT_PENDING.value,
        reason=f"worker_processed:{envelope.event_id}",
        actor=worker_actor,
        commit=False,
        emit_outbox=False,
    )


async def _record_failed_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    envelope: EventEnvelope,
    consumer_name: str,
    queue_name: str,
    attempts: int,
    error_message: str,
) -> None:
    async with session_factory() as db:
        stmt = (
            pg_insert(FailedJob)
            .values(
                organization_id=envelope.organization_id,
                event_id=envelope.event_id,
                event_type=envelope.event_type,
                consumer_name=consumer_name,
                queue_name=queue_name,
                correlation_id=envelope.correlation_id,
                payload=envelope.model_dump(mode="json"),
                attempts=attempts,
                error_message=error_message[:2000],
                status=FailedJobStatus.DEAD_LETTERED.value,
            )
            .on_conflict_do_update(
                constraint="uq_failed_jobs_consumer_event",
                set_={
                    "attempts": attempts,
                    "error_message": error_message[:2000],
                    "status": FailedJobStatus.DEAD_LETTERED.value,
                },
            )
        )
        await db.execute(stmt)
        await db.commit()


async def process_incoming_message(
    message: AbstractIncomingMessage,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    topology: RabbitMQTopology,
    settings: Settings,
    handler: EventHandler = handle_order_event_payload,
    consumer_name: str = CONSUMER_NAME,
    before_commit_hook: CrashHook | None = None,
    after_commit_hook: CrashHook | None = None,
) -> None:
    """Process one RabbitMQ delivery with DB-backed idempotency, manual ack after commit, and retry/DLQ."""
    headers = dict(message.headers or {})
    attempt = int(headers.get("x-attempt", 1))

    try:
        envelope = EventEnvelope.model_validate_json(message.body)
    except ValidationError as exc:
        logger.warning("Invalid event envelope; routing directly to DLQ: %s", exc)
        await publish_persistent_message(
            topology.dlx_exchange,
            body=message.body,
            routing_key="order.dlq",
            event_id=str(message.message_id or "invalid"),
            correlation_id=str(message.correlation_id or "invalid"),
            headers={**headers, "x-attempt": attempt, "x-error": str(exc)[:500]},
        )
        await message.ack()
        return

    corr_token = correlation_id_ctx.set(envelope.correlation_id)
    try:
        return await _process_validated_envelope(
            message,
            envelope=envelope,
            headers=headers,
            attempt=attempt,
            session_factory=session_factory,
            topology=topology,
            settings=settings,
            handler=handler,
            consumer_name=consumer_name,
            before_commit_hook=before_commit_hook,
            after_commit_hook=after_commit_hook,
        )
    finally:
        correlation_id_ctx.reset(corr_token)


async def _process_validated_envelope(
    message: AbstractIncomingMessage,
    *,
    envelope: EventEnvelope,
    headers: dict,
    attempt: int,
    session_factory: async_sessionmaker[AsyncSession],
    topology: RabbitMQTopology,
    settings: Settings,
    handler: EventHandler,
    consumer_name: str,
    before_commit_hook: CrashHook | None,
    after_commit_hook: CrashHook | None,
) -> None:

    try:
        async with session_factory() as db:
            inserted_id = await db.scalar(
                pg_insert(ProcessedEvent)
                .values(
                    organization_id=envelope.organization_id,
                    consumer_name=consumer_name,
                    event_id=envelope.event_id,
                    event_type=envelope.event_type,
                    correlation_id=envelope.correlation_id,
                )
                .on_conflict_do_nothing(constraint="uq_processed_events_consumer_event")
                .returning(ProcessedEvent.id)
            )
            if inserted_id is None:
                await db.commit()
                await message.ack()
                return

            await handler(db, envelope)
            await _invoke_hook(before_commit_hook)
            await db.commit()
    except Exception as exc:
        error_text = str(exc) or exc.__class__.__name__
        logger.warning(
            "Worker error for event_id=%s correlation_id=%s attempt=%d/%d: %s",
            envelope.event_id,
            envelope.correlation_id,
            attempt,
            settings.worker_max_attempts,
            error_text,
        )
        if attempt < settings.worker_max_attempts:
            delay_seconds = calculate_backoff_ms(attempt, settings.worker_retry_delay_ms) / 1000.0
            await publish_persistent_message(
                topology.retry_exchange,
                body=envelope.model_dump_json().encode("utf-8"),
                routing_key="order.retry",
                event_id=envelope.event_id,
                correlation_id=envelope.correlation_id,
                headers={
                    **headers,
                    "x-attempt": attempt + 1,
                    "x-last-error": error_text[:500],
                },
                expiration_seconds=delay_seconds,
            )
            await message.ack()
            return

        await _record_failed_job(
            session_factory,
            envelope=envelope,
            consumer_name=consumer_name,
            queue_name=settings.rabbitmq_queue,
            attempts=attempt,
            error_message=error_text,
        )
        await publish_persistent_message(
            topology.dlx_exchange,
            body=envelope.model_dump_json().encode("utf-8"),
            routing_key="order.dlq",
            event_id=envelope.event_id,
            correlation_id=envelope.correlation_id,
            headers={
                **headers,
                "x-attempt": attempt,
                "x-error": error_text[:500],
            },
        )
        await message.ack()
        return

    await _invoke_hook(after_commit_hook)
    # Manual ack is strictly sent only after the DB transaction commits.
    await message.ack()


async def _publisher_loop(
    session_factory: async_sessionmaker[AsyncSession],
    topology: RabbitMQTopology,
    settings: Settings,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            await publish_pending_outbox_batch(
                session_factory,
                topology.exchange,
                batch_size=settings.outbox_batch_size,
            )
        except Exception as exc:
            logger.warning("Outbox publisher iteration failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.outbox_poll_interval_seconds)
        except TimeoutError:
            pass


async def _expiry_loop(
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            async with session_factory() as db:
                expired = await expire_stale_reservations(db)
                if expired:
                    logger.info("Expired %d stale inventory reservations", len(expired))
        except Exception as exc:
            logger.warning("Reservation expiry sweep failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.expiry_poll_interval_seconds)
        except TimeoutError:
            pass


async def _connect_rabbitmq_with_retry(url: str, *, max_attempts: int = 30, delay_seconds: float = 2.0):
    for attempt in range(1, max_attempts + 1):
        try:
            return await aio_pika.connect_robust(url)
        except Exception as exc:
            if attempt == max_attempts:
                raise
            logger.warning("RabbitMQ not ready yet (attempt %d/%d): %s", attempt, max_attempts, exc)
            await asyncio.sleep(delay_seconds)


async def run_worker() -> None:
    settings = get_settings()
    connection = await _connect_rabbitmq_with_retry(settings.rabbitmq_url)
    stop_event = asyncio.Event()

    async with connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=10)
        topology = await declare_rabbitmq_topology(channel, settings)
        logger.info("Worker connected to RabbitMQ; consuming queue=%s", settings.rabbitmq_queue)

        async def on_message(message: AbstractIncomingMessage) -> None:
            await process_incoming_message(
                message,
                session_factory=AsyncSessionLocal,
                topology=topology,
                settings=settings,
            )

        consumer_tag = await topology.queue.consume(on_message, no_ack=False)
        publisher_task = asyncio.create_task(
            _publisher_loop(AsyncSessionLocal, topology, settings, stop_event)
        )
        expiry_task = asyncio.create_task(
            _expiry_loop(AsyncSessionLocal, settings, stop_event)
        )
        try:
            await stop_event.wait()
        finally:
            stop_event.set()
            await topology.queue.cancel(consumer_tag)
            await publisher_task
            await expiry_task


if __name__ == "__main__":
    configure_logging()
    asyncio.run(run_worker())
