import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import aio_pika
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, get_settings
from app.db import get_db
from app.main import app
from app.messaging.rabbitmq import declare_rabbitmq_topology, publish_persistent_message
from app.models import (
    FailedJob,
    FailedJobStatus,
    Order,
    OrderStatus,
    Organization,
    OutboxEvent,
    OutboxStatus,
    ProcessedEvent,
)
from app.schemas import EventEnvelope
from app.services.outbox import publish_pending_outbox_batch
from app.worker import calculate_backoff_ms, process_incoming_message


def test_m5_routes_and_envelope_defaults() -> None:
    paths = {route.path for route in app.routes}
    assert {
        "/events/outbox",
        "/events/processed",
        "/events/failed-jobs",
        "/events/failed-jobs/{failed_job_id}",
    }.issubset(paths)

    env = EventEnvelope(
        event_id="evt-1",
        event_type="order.allocated",
        occurred_at=datetime.now(timezone.utc),
        correlation_id="corr-1",
        organization_id=1,
        aggregate_type="order",
        aggregate_id="10",
        payload={"order_id": 10},
    )
    assert env.event_version == 1
    assert calculate_backoff_ms(1, 250) == 250
    assert calculate_backoff_ms(2, 250) == 500
    assert calculate_backoff_ms(3, 250) == 1000


async def _register_org(client: AsyncClient, tag: str) -> tuple[str, int]:
    slug = f"m5-{tag}-{uuid4().hex[:8]}"
    resp = await client.post(
        "/auth/register",
        json={
            "organization_name": f"Org {slug}",
            "organization_slug": slug,
            "email": f"admin-{slug}@example.com",
            "password": "StrongTestPassword123!",
        },
    )
    assert resp.status_code == 201, resp.text
    token = resp.json()["access_token"]
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    return token, me.json()["organization_id"]


@pytest.fixture
async def m5_context():
    base = get_settings()
    suffix = uuid4().hex[:8]
    test_settings = Settings(
        database_url=base.database_url,
        rabbitmq_url=base.rabbitmq_url,
        rabbitmq_exchange=f"test.events.{suffix}",
        rabbitmq_queue=f"test.worker.orders.{suffix}",
        rabbitmq_retry_queue=f"test.worker.orders.retry.{suffix}",
        rabbitmq_retry_exchange=f"test.events.retry.{suffix}",
        rabbitmq_dlq=f"test.worker.orders.dlq.{suffix}",
        rabbitmq_dlx=f"test.events.dlx.{suffix}",
        worker_max_attempts=3,
        worker_retry_delay_ms=100,
    )
    engine = create_async_engine(base.database_url, pool_size=10, max_overflow=5, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    created_org_ids: list[int] = []

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    connection = await aio_pika.connect_robust(test_settings.rabbitmq_url)
    channel = await connection.channel()
    topology = await declare_rabbitmq_topology(channel, test_settings)

    try:
        yield session_factory, topology, test_settings, created_org_ids
    finally:
        app.dependency_overrides.pop(get_db, None)
        for q_name in (test_settings.rabbitmq_queue, test_settings.rabbitmq_retry_queue, test_settings.rabbitmq_dlq):
            try:
                await channel.queue_delete(q_name)
            except Exception:
                pass
        for ex_name in (
            test_settings.rabbitmq_exchange,
            test_settings.rabbitmq_retry_exchange,
            test_settings.rabbitmq_dlx,
        ):
            try:
                await channel.exchange_delete(ex_name)
            except Exception:
                pass
        await connection.close()
        if created_org_ids:
            async with session_factory() as cleanup:
                await cleanup.execute(delete(Order).where(Order.organization_id.in_(created_org_ids)))
                await cleanup.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
                await cleanup.commit()
        await engine.dispose()


async def _get_next_message(queue: aio_pika.abc.AbstractQueue, timeout: float = 5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        msg = await queue.get(no_ack=False, fail=False)
        if msg is not None:
            return msg
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for RabbitMQ message in {queue.name}")


@pytest.mark.asyncio
async def test_transactional_outbox_rabbitmq_publish_and_idempotent_worker(m5_context) -> None:
    session_factory, topology, test_settings, created_org_ids = m5_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "alpha")
        token_b, org_b = await _register_org(client, "beta")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        prod_id = (
            await client.post("/products", headers=headers_a, json={"sku": "SKU-M5-1", "name": "Outbox Item"})
        ).json()["id"]
        wh_id = (
            await client.post(
                "/warehouses",
                headers=headers_a,
                json={"code": "WH-M5", "name": "M5 Hub", "priority": 1, "delivery_regions": ["US-EAST"]},
            )
        ).json()["id"]
        await client.post(
            "/inventory/adjust",
            headers=headers_a,
            json={"warehouse_id": wh_id, "product_id": prod_id, "quantity_delta": 5},
        )

        # Failed order must roll back and leave zero outbox rows
        bad_order = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "m5-short", "X-Correlation-ID": "corr-short"},
            json={"delivery_region": "US-EAST", "items": [{"product_id": prod_id, "quantity": 99}]},
        )
        assert bad_order.status_code == 409
        outbox_after_fail = await client.get(
            "/events/outbox", headers=headers_a, params={"correlation_id": "corr-short"}
        )
        assert outbox_after_fail.status_code == 200
        assert outbox_after_fail.json() == []

        # Valid order persists outbox event atomically with correlation_id
        order_resp = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "m5-ok-1", "X-Correlation-ID": "corr-m5-1"},
            json={"delivery_region": "US-EAST", "items": [{"product_id": prod_id, "quantity": 2}]},
        )
        assert order_resp.status_code == 201, order_resp.text
        order_id = order_resp.json()["id"]

        outbox_a = (await client.get("/events/outbox", headers=headers_a, params={"correlation_id": "corr-m5-1"})).json()
        assert len(outbox_a) == 1
        assert outbox_a[0]["status"] == OutboxStatus.PENDING.value
        assert outbox_a[0]["event_type"] == "order.allocated"
        assert outbox_a[0]["event_version"] == 1
        event_id = outbox_a[0]["event_id"]

        # Tenant isolation on /events/outbox
        outbox_b = (await client.get("/events/outbox", headers=headers_b)).json()
        assert outbox_b == []

        # Publish pending outbox rows to real RabbitMQ
        published = await publish_pending_outbox_batch(session_factory, topology.exchange)
        assert published == 1

        outbox_published = (
            await client.get("/events/outbox", headers=headers_a, params={"correlation_id": "corr-m5-1"})
        ).json()
        assert outbox_published[0]["status"] == OutboxStatus.PUBLISHED.value

        # Worker consumes message from RabbitMQ and commits order state + ProcessedEvent before ack
        msg = await _get_next_message(topology.queue)
        await process_incoming_message(
            msg,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
        )

        updated_order = (await client.get(f"/orders/{order_id}", headers=headers_a)).json()
        assert updated_order["status"] == OrderStatus.PAYMENT_PENDING.value
        history_count = len(updated_order["status_history"])

        # Simulate duplicate redelivery of the exact same event_id -> idempotent no-op
        envelope_json = EventEnvelope.model_validate(outbox_a[0]["payload"]).model_dump_json().encode("utf-8")
        await publish_persistent_message(
            topology.exchange,
            body=envelope_json,
            routing_key="order.allocated",
            event_id=event_id,
            correlation_id="corr-m5-1",
            headers={"x-attempt": 1},
        )
        dup_msg = await _get_next_message(topology.queue)
        await process_incoming_message(
            dup_msg,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
        )

        order_after_dup = (await client.get(f"/orders/{order_id}", headers=headers_a)).json()
        assert len(order_after_dup["status_history"]) == history_count
        processed = (await client.get("/events/processed", headers=headers_a, params={"event_id": event_id})).json()
        assert len(processed) == 1


@pytest.mark.asyncio
async def test_transient_failure_retries_and_recovers(m5_context) -> None:
    session_factory, topology, test_settings, created_org_ids = m5_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        _, org_id = await _register_org(client, "retry")
        created_org_ids.append(org_id)

    event_id = f"evt-retry-{uuid4().hex[:8]}"
    envelope = EventEnvelope(
        event_id=event_id,
        event_type="order.allocated",
        occurred_at=datetime.now(timezone.utc),
        correlation_id="corr-retry-1",
        organization_id=org_id,
        aggregate_type="order",
        aggregate_id="999",
        payload={"order_id": 999},
    )
    await publish_persistent_message(
        topology.exchange,
        body=envelope.model_dump_json().encode("utf-8"),
        routing_key="order.allocated",
        event_id=event_id,
        correlation_id="corr-retry-1",
        headers={"x-attempt": 1},
    )

    attempts: list[int] = []

    async def flaky_handler(db: AsyncSession, env: EventEnvelope) -> None:
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise RuntimeError("transient connection drop")

    # Attempt 1 fails -> schedules TTL retry into retry_queue -> dead-letters back to main queue
    msg1 = await _get_next_message(topology.queue)
    await process_incoming_message(
        msg1,
        session_factory=session_factory,
        topology=topology,
        settings=test_settings,
        handler=flaky_handler,
    )

    # Attempt 2 arrives after RabbitMQ TTL expiration and succeeds
    msg2 = await _get_next_message(topology.queue, timeout=5.0)
    assert int((msg2.headers or {})["x-attempt"]) == 2
    await process_incoming_message(
        msg2,
        session_factory=session_factory,
        topology=topology,
        settings=test_settings,
        handler=flaky_handler,
    )

    assert attempts == [1, 2]
    async with session_factory() as db:
        processed = await db.scalar(select(ProcessedEvent).where(ProcessedEvent.event_id == event_id))
        failed = await db.scalar(select(FailedJob).where(FailedJob.event_id == event_id))
        assert processed is not None
        assert failed is None


@pytest.mark.asyncio
async def test_exhausted_failure_routes_to_dlq_and_failed_jobs(m5_context) -> None:
    session_factory, topology, base_settings, created_org_ids = m5_context
    test_settings = base_settings.model_copy(update={"worker_max_attempts": 2, "worker_retry_delay_ms": 50})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "dlq-a")
        token_b, org_b = await _register_org(client, "dlq-b")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        event_id = f"evt-dlq-{uuid4().hex[:8]}"
        envelope = EventEnvelope(
            event_id=event_id,
            event_type="order.allocated",
            occurred_at=datetime.now(timezone.utc),
            correlation_id="corr-dlq-1",
            organization_id=org_a,
            aggregate_type="order",
            aggregate_id="555",
            payload={"order_id": 555},
        )
        await publish_persistent_message(
            topology.exchange,
            body=envelope.model_dump_json().encode("utf-8"),
            routing_key="order.allocated",
            event_id=event_id,
            correlation_id="corr-dlq-1",
            headers={"x-attempt": 1},
        )

        async def always_fail(db: AsyncSession, env: EventEnvelope) -> None:
            raise RuntimeError("permanent downstream outage")

        # Attempt 1 -> retry queue
        msg1 = await _get_next_message(topology.queue)
        await process_incoming_message(
            msg1,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
            handler=always_fail,
        )

        # Attempt 2 -> exhausted -> FailedJob persisted + DLQ message published
        msg2 = await _get_next_message(topology.queue, timeout=5.0)
        assert int((msg2.headers or {})["x-attempt"]) == 2
        await process_incoming_message(
            msg2,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
            handler=always_fail,
        )

        dlq_msg = await _get_next_message(topology.dlq, timeout=5.0)
        dlq_env = EventEnvelope.model_validate_json(dlq_msg.body)
        assert dlq_env.event_id == event_id
        await dlq_msg.ack()

        jobs_a = (await client.get("/events/failed-jobs", headers=headers_a, params={"event_id": event_id})).json()
        assert len(jobs_a) == 1
        job = jobs_a[0]
        assert job["status"] == FailedJobStatus.DEAD_LETTERED.value
        assert job["attempts"] == 2
        assert "permanent downstream outage" in job["error_message"]
        assert job["correlation_id"] == "corr-dlq-1"

        single = await client.get(f"/events/failed-jobs/{job['id']}", headers=headers_a)
        assert single.status_code == 200
        # Tenant isolation on failed jobs
        assert (await client.get(f"/events/failed-jobs/{job['id']}", headers=headers_b)).status_code == 404
