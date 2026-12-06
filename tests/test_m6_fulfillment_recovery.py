import asyncio
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import aio_pika
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings, get_settings
from app.db import get_db
from app.dependencies import Principal
from app.main import app
from app.messaging.rabbitmq import declare_rabbitmq_topology, publish_persistent_message
from app.models import (
    FailedJob,
    FailedJobStatus,
    InventoryItem,
    InventoryMovement,
    InventoryReservation,
    Order,
    OrderStatus,
    Organization,
    OutboxEvent,
    PaymentStatus,
    ProcessedEvent,
    ReservationStatus,
    ShipmentStatus,
)
from app.schemas import EventEnvelope
from app.services.inventory import reserve_inventory
from app.services.outbox import publish_pending_outbox_batch
from app.services.webhooks import compute_webhook_signature, verify_webhook_signature
from app.worker import SimulatedWorkerCrash, process_incoming_message


def test_m6_routes_and_hmac_verification() -> None:
    paths = {route.path for route in app.routes}
    assert {
        "/fulfillment/orders/{order_id}/pay",
        "/fulfillment/orders/{order_id}/ship",
        "/fulfillment/orders/{order_id}/payment",
        "/fulfillment/orders/{order_id}/shipment",
        "/fulfillment/reservations/expire",
        "/webhooks/{provider}",
        "/events/failed-jobs/{failed_job_id}/replay",
    }.issubset(paths)

    body = b'{"webhook_event_id":"wh-1","event_type":"payment.succeeded","order_id":1}'
    secret = "test-secret"
    sig = compute_webhook_signature(body, secret)
    assert verify_webhook_signature(body, sig, secret)
    assert verify_webhook_signature(body, sig.removeprefix("sha256="), secret)
    assert not verify_webhook_signature(body + b" ", sig, secret)
    assert not verify_webhook_signature(body, None, secret)
    assert not verify_webhook_signature(body, "sha256=deadbeef", secret)


async def _register_org(client: AsyncClient, tag: str) -> tuple[str, int]:
    slug = f"m6-{tag}-{uuid4().hex[:8]}"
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
async def m6_context():
    base = get_settings()
    suffix = uuid4().hex[:8]
    test_settings = Settings(
        database_url=base.database_url,
        rabbitmq_url=base.rabbitmq_url,
        rabbitmq_exchange=f"test.m6.events.{suffix}",
        rabbitmq_queue=f"test.m6.worker.orders.{suffix}",
        rabbitmq_retry_queue=f"test.m6.worker.orders.retry.{suffix}",
        rabbitmq_retry_exchange=f"test.m6.events.retry.{suffix}",
        rabbitmq_dlq=f"test.m6.worker.orders.dlq.{suffix}",
        rabbitmq_dlx=f"test.m6.events.dlx.{suffix}",
        webhook_hmac_secret=base.webhook_hmac_secret,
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


async def _setup_catalog_and_stock(client: AsyncClient, headers: dict[str, str], stock: int = 20) -> tuple[int, int]:
    prod_id = (
        await client.post("/products", headers=headers, json={"sku": f"SKU-{uuid4().hex[:6]}", "name": "M6 Item"})
    ).json()["id"]
    wh_id = (
        await client.post(
            "/warehouses",
            headers=headers,
            json={"code": f"WH-{uuid4().hex[:6]}", "name": "M6 Hub", "priority": 1, "delivery_regions": ["US-EAST"]},
        )
    ).json()["id"]
    adj = await client.post(
        "/inventory/adjust",
        headers=headers,
        json={"warehouse_id": wh_id, "product_id": prod_id, "quantity_delta": stock, "reason": "seed"},
    )
    assert adj.status_code == 200
    return wh_id, prod_id


async def _get_next_message(queue: aio_pika.abc.AbstractQueue, timeout: float = 5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        msg = await queue.get(no_ack=False, fail=False)
        if msg is not None:
            return msg
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for RabbitMQ message in {queue.name}")


@pytest.mark.asyncio
async def test_providers_compensation_and_hmac_webhooks(m6_context) -> None:
    session_factory, _, test_settings, created_org_ids = m6_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "prov-a")
        token_b, org_b = await _register_org(client, "prov-b")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        wh_id, prod_id = await _setup_catalog_and_stock(client, headers_a, stock=20)

        # 1. Payment success + shipping success
        o1 = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-ok"},
                json={"delivery_region": "US-EAST", "items": [{"product_id": prod_id, "quantity": 3}]},
            )
        ).json()
        pay1 = await client.post(f"/fulfillment/orders/{o1['id']}/pay", headers=headers_a, json={"outcome": "success"})
        assert pay1.status_code == 200, pay1.text
        assert pay1.json()["status"] == PaymentStatus.SUCCEEDED.value
        assert (await client.get(f"/orders/{o1['id']}", headers=headers_a)).json()["status"] == OrderStatus.PAID.value

        ship1 = await client.post(f"/fulfillment/orders/{o1['id']}/ship", headers=headers_a, json={"outcome": "success"})
        assert ship1.status_code == 200, ship1.text
        assert ship1.json()["status"] == ShipmentStatus.DISPATCHED.value
        assert (await client.get(f"/orders/{o1['id']}", headers=headers_a)).json()["status"] == OrderStatus.SHIPPED.value

        # Tenant isolation on payment/shipment reads
        assert (await client.get(f"/fulfillment/orders/{o1['id']}/payment", headers=headers_b)).status_code == 404
        assert (await client.get(f"/fulfillment/orders/{o1['id']}/shipment", headers=headers_b)).status_code == 404

        # 2. Payment failure compensates inventory reservations
        o2 = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-pay-fail"},
                json={
                    "delivery_region": "US-EAST",
                    "external_reference": "PAY_FAIL",
                    "items": [{"product_id": prod_id, "quantity": 4}],
                },
            )
        ).json()
        pay2 = await client.post(f"/fulfillment/orders/{o2['id']}/pay", headers=headers_a)
        assert pay2.status_code == 200, pay2.text
        assert pay2.json()["status"] == PaymentStatus.FAILED.value
        assert (await client.get(f"/orders/{o2['id']}", headers=headers_a)).json()["status"] == OrderStatus.FAILED.value

        # 3. Shipping failure after payment compensates inventory reservations
        o3 = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-ship-fail"},
                json={
                    "delivery_region": "US-EAST",
                    "external_reference": "SHIP_FAIL",
                    "items": [{"product_id": prod_id, "quantity": 5}],
                },
            )
        ).json()
        assert (await client.post(f"/fulfillment/orders/{o3['id']}/pay", headers=headers_a)).json()["status"] == "succeeded"
        ship3 = await client.post(f"/fulfillment/orders/{o3['id']}/ship", headers=headers_a)
        assert ship3.status_code == 200, ship3.text
        assert ship3.json()["status"] == ShipmentStatus.FAILED.value
        assert (await client.get(f"/orders/{o3['id']}", headers=headers_a)).json()["status"] == OrderStatus.FAILED.value

        # 4. Delayed payment + delayed shipping + HMAC webhook verification + duplicate + out-of-order protection
        o4 = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-delay"},
                json={
                    "delivery_region": "US-EAST",
                    "external_reference": "PAY_DELAY SHIP_DELAY",
                    "items": [{"product_id": prod_id, "quantity": 2}],
                },
            )
        ).json()
        pay4 = await client.post(f"/fulfillment/orders/{o4['id']}/pay", headers=headers_a)
        assert pay4.status_code == 200 and pay4.json()["status"] == PaymentStatus.DELAYED.value
        assert (await client.get(f"/orders/{o4['id']}", headers=headers_a)).json()["status"] == OrderStatus.PAYMENT_PENDING.value

        async def post_webhook(provider: str, body_dict: dict, signature_override: str | None = None):
            raw = json.dumps(body_dict).encode("utf-8")
            sig = signature_override if signature_override is not None else compute_webhook_signature(raw, test_settings.webhook_hmac_secret)
            return await client.post(
                f"/webhooks/{provider}",
                content=raw,
                headers={"Content-Type": "application/json", "X-Webhook-Signature": sig},
            )

        # Invalid signature rejected
        bad_wh = await post_webhook(
            "payment",
            {"webhook_event_id": "wh-bad", "event_type": "payment.succeeded", "order_id": o4["id"]},
            signature_override="sha256=invalid",
        )
        assert bad_wh.status_code == 401

        # Valid payment webhook advances payment_pending -> paid
        wh_pay = await post_webhook(
            "payment",
            {"webhook_event_id": "wh-pay-1", "event_type": "payment.succeeded", "order_id": o4["id"]},
        )
        assert wh_pay.status_code == 200 and wh_pay.json()["status"] == "processed"
        assert wh_pay.json()["order_status"] == OrderStatus.PAID.value

        # Delayed shipment keeps order in paid
        ship4 = await client.post(f"/fulfillment/orders/{o4['id']}/ship", headers=headers_a)
        assert ship4.status_code == 200 and ship4.json()["status"] == ShipmentStatus.DELAYED.value

        # Out-of-order shipment.delivered before shipment.dispatched is safely ignored
        wh_ooo = await post_webhook(
            "shipping",
            {"webhook_event_id": "wh-ship-ooo", "event_type": "shipment.delivered", "order_id": o4["id"]},
        )
        assert wh_ooo.status_code == 200 and wh_ooo.json()["status"] == "ignored_out_of_order"
        assert wh_ooo.json()["order_status"] == OrderStatus.PAID.value

        # Dispatch webhook advances paid -> shipped; duplicate delivery is harmless
        wh_disp = await post_webhook(
            "shipping",
            {"webhook_event_id": "wh-ship-disp", "event_type": "shipment.dispatched", "order_id": o4["id"]},
        )
        assert wh_disp.status_code == 200 and wh_disp.json()["order_status"] == OrderStatus.SHIPPED.value

        wh_disp_dup = await post_webhook(
            "shipping",
            {"webhook_event_id": "wh-ship-disp", "event_type": "shipment.dispatched", "order_id": o4["id"]},
        )
        assert wh_disp_dup.status_code == 200 and wh_disp_dup.json()["status"] == "duplicate"

        # Final delivered webhook advances shipped -> delivered
        wh_deliv = await post_webhook(
            "shipping",
            {"webhook_event_id": "wh-ship-deliv", "event_type": "shipment.delivered", "order_id": o4["id"]},
        )
        assert wh_deliv.status_code == 200 and wh_deliv.json()["order_status"] == OrderStatus.DELIVERED.value

        # Check final inventory: only o1 (3) + o4 (2) remain reserved = 5; o2 (4) and o3 (5) were compensated!
        inv = (await client.get("/inventory", headers=headers_a, params={"warehouse_id": wh_id})).json()[0]
        assert inv["on_hand"] == 20
        assert inv["reserved"] == 5
        assert inv["available"] == 15


@pytest.mark.asyncio
async def test_reservation_expiry_and_failed_job_replay(m6_context) -> None:
    session_factory, topology, test_settings, created_org_ids = m6_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "exp-a")
        token_b, org_b = await _register_org(client, "exp-b")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        wh_id, prod_id = await _setup_catalog_and_stock(client, headers_a, stock=10)

        # 1. Reservation expiry & order compensation
        o_exp = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-expire"},
                json={"delivery_region": "US-EAST", "items": [{"product_id": prod_id, "quantity": 3}]},
            )
        ).json()
        res_id = o_exp["allocations"][0]["reservation_id"]

        async with session_factory() as db:
            await db.execute(
                update(InventoryReservation)
                .where(InventoryReservation.id == res_id)
                .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=60))
            )
            await db.commit()

        exp_resp = await client.post("/fulfillment/reservations/expire", headers=headers_a)
        assert exp_resp.status_code == 200, exp_resp.text
        assert res_id in exp_resp.json()["expired_reservation_ids"]

        o_exp_after = (await client.get(f"/orders/{o_exp['id']}", headers=headers_a)).json()
        assert o_exp_after["status"] == OrderStatus.CANCELLED.value
        inv_after_exp = (await client.get("/inventory", headers=headers_a, params={"warehouse_id": wh_id})).json()[0]
        assert inv_after_exp["reserved"] == 0
        assert inv_after_exp["available"] == 10

        async with session_factory() as db:
            res_row = await db.get(InventoryReservation, res_id)
            assert res_row is not None and res_row.status == ReservationStatus.EXPIRED.value

        # 2. Manual failed-job replay
        o_rep = (
            await client.post(
                "/orders",
                headers={**headers_a, "Idempotency-Key": "m6-replay"},
                json={"delivery_region": "US-EAST", "items": [{"product_id": prod_id, "quantity": 2}]},
            )
        ).json()

        # Mark prior org_a outbox rows published so publisher only picks up the replayed event
        async with session_factory() as db:
            initial_outbox = await db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.organization_id == org_a,
                    OutboxEvent.aggregate_id == str(o_rep["id"]),
                )
            )
            assert initial_outbox is not None
            await db.execute(
                update(OutboxEvent)
                .where(OutboxEvent.organization_id == org_a)
                .values(status="published")
            )

            failed_job = FailedJob(
                organization_id=org_a,
                event_id=initial_outbox.event_id,
                event_type=initial_outbox.event_type,
                consumer_name="order_fulfillment_worker",
                queue_name=test_settings.rabbitmq_queue,
                correlation_id="corr-replay-1",
                payload=initial_outbox.payload,
                attempts=3,
                error_message="simulated outage",
                status=FailedJobStatus.DEAD_LETTERED.value,
            )
            db.add(failed_job)
            await db.commit()
            await db.refresh(failed_job)
            job_id = failed_job.id

        # Cross-tenant replay denied
        assert (await client.post(f"/events/failed-jobs/{job_id}/replay", headers=headers_b)).status_code == 404

        replay = await client.post(f"/events/failed-jobs/{job_id}/replay", headers=headers_a)
        assert replay.status_code == 200, replay.text
        assert replay.json()["status"] == FailedJobStatus.REPLAYED.value
        # Replaying again returns conflict
        assert (await client.post(f"/events/failed-jobs/{job_id}/replay", headers=headers_a)).status_code == 409

        published = await publish_pending_outbox_batch(session_factory, topology.exchange)
        assert published == 1
        msg = await _get_next_message(topology.queue)
        await process_incoming_message(
            msg,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
        )
        o_rep_after = (await client.get(f"/orders/{o_rep['id']}", headers=headers_a)).json()
        assert o_rep_after["status"] == OrderStatus.PAYMENT_PENDING.value


@pytest.mark.asyncio
async def test_worker_crash_after_reservation_commit_before_ack(m6_context) -> None:
    session_factory, topology, test_settings, created_org_ids = m6_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token, org_id = await _register_org(client, "crash-after")
        created_org_ids.append(org_id)
        headers = {"Authorization": f"Bearer {token}"}
        wh_id, prod_id = await _setup_catalog_and_stock(client, headers, stock=10)

    event_id = f"evt-crash-after-{uuid4().hex[:8]}"
    envelope = EventEnvelope(
        event_id=event_id,
        event_type="order.reserve_requested",
        occurred_at=datetime.now(timezone.utc),
        correlation_id="corr-crash-after",
        organization_id=org_id,
        aggregate_type="order",
        aggregate_id="1",
        payload={"warehouse_id": wh_id, "product_id": prod_id, "quantity": 3},
    )

    async def reserve_handler(db: AsyncSession, env: EventEnvelope) -> None:
        actor = Principal("worker", 0, env.organization_id, "system_worker", None)
        await reserve_inventory(
            db,
            organization_id=env.organization_id,
            warehouse_id=int(env.payload["warehouse_id"]),
            product_id=int(env.payload["product_id"]),
            quantity=int(env.payload["quantity"]),
            reservation_key=f"worker-res:{env.event_id}",
            reason="worker crash recovery test",
            actor=actor,
            commit=False,
        )

    await publish_persistent_message(
        topology.exchange,
        body=envelope.model_dump_json().encode("utf-8"),
        routing_key="order.reserve_requested",
        event_id=event_id,
        correlation_id="corr-crash-after",
        headers={"x-attempt": 1},
    )

    # Consumer 1 crashes AFTER reservation DB commit and BEFORE message.ack()
    conn1 = await aio_pika.connect_robust(test_settings.rabbitmq_url)
    ch1 = await conn1.channel()
    q1 = await ch1.declare_queue(test_settings.rabbitmq_queue, durable=True)
    msg1 = await _get_next_message(q1)

    def crash_after_commit() -> None:
        raise SimulatedWorkerCrash("simulated crash after DB commit before ack")

    with pytest.raises(SimulatedWorkerCrash):
        await process_incoming_message(
            msg1,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
            handler=reserve_handler,
            after_commit_hook=crash_after_commit,
        )
    await conn1.close()

    # Consumer 2 receives RabbitMQ redelivery -> idempotent skip -> acks without double-reserving
    conn2 = await aio_pika.connect_robust(test_settings.rabbitmq_url)
    ch2 = await conn2.channel()
    q2 = await ch2.declare_queue(test_settings.rabbitmq_queue, durable=True)
    msg2 = await _get_next_message(q2)
    assert msg2.redelivered is True

    await process_incoming_message(
        msg2,
        session_factory=session_factory,
        topology=topology,
        settings=test_settings,
        handler=reserve_handler,
    )
    await conn2.close()

    async with session_factory() as db:
        item = await db.scalar(
            select(InventoryItem).where(
                InventoryItem.organization_id == org_id,
                InventoryItem.warehouse_id == wh_id,
                InventoryItem.product_id == prod_id,
            )
        )
        assert item is not None
        assert item.on_hand == 10
        assert item.reserved == 3
        assert item.available == 7

        reservations = (
            await db.scalars(
                select(InventoryReservation).where(
                    InventoryReservation.organization_id == org_id,
                    InventoryReservation.warehouse_id == wh_id,
                    InventoryReservation.product_id == prod_id,
                )
            )
        ).all()
        assert len(reservations) == 1
        assert reservations[0].quantity == 3

        movements = (
            await db.scalars(
                select(InventoryMovement).where(
                    InventoryMovement.organization_id == org_id,
                    InventoryMovement.warehouse_id == wh_id,
                    InventoryMovement.product_id == prod_id,
                    InventoryMovement.movement_type == "reserve",
                )
            )
        ).all()
        assert len(movements) == 1

        processed = (
            await db.scalars(select(ProcessedEvent).where(ProcessedEvent.event_id == event_id))
        ).all()
        assert len(processed) == 1


@pytest.mark.asyncio
async def test_worker_crash_before_transaction_commit(m6_context) -> None:
    session_factory, topology, test_settings, created_org_ids = m6_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token, org_id = await _register_org(client, "crash-before")
        created_org_ids.append(org_id)
        headers = {"Authorization": f"Bearer {token}"}
        wh_id, prod_id = await _setup_catalog_and_stock(client, headers, stock=10)

    event_id = f"evt-crash-before-{uuid4().hex[:8]}"
    envelope = EventEnvelope(
        event_id=event_id,
        event_type="order.reserve_requested",
        occurred_at=datetime.now(timezone.utc),
        correlation_id="corr-crash-before",
        organization_id=org_id,
        aggregate_type="order",
        aggregate_id="2",
        payload={"warehouse_id": wh_id, "product_id": prod_id, "quantity": 3},
    )

    async def reserve_handler(db: AsyncSession, env: EventEnvelope) -> None:
        actor = Principal("worker", 0, env.organization_id, "system_worker", None)
        await reserve_inventory(
            db,
            organization_id=env.organization_id,
            warehouse_id=int(env.payload["warehouse_id"]),
            product_id=int(env.payload["product_id"]),
            quantity=int(env.payload["quantity"]),
            reservation_key=f"worker-res:{env.event_id}",
            reason="worker crash before commit test",
            actor=actor,
            commit=False,
        )

    await publish_persistent_message(
        topology.exchange,
        body=envelope.model_dump_json().encode("utf-8"),
        routing_key="order.reserve_requested",
        event_id=event_id,
        correlation_id="corr-crash-before",
        headers={"x-attempt": 1},
    )

    # Consumer 1 crashes BEFORE DB transaction commit
    conn1 = await aio_pika.connect_robust(test_settings.rabbitmq_url)
    ch1 = await conn1.channel()
    q1 = await ch1.declare_queue(test_settings.rabbitmq_queue, durable=True)
    msg1 = await _get_next_message(q1)

    def crash_before_commit() -> None:
        raise SimulatedWorkerCrash("simulated crash before DB commit")

    with pytest.raises(SimulatedWorkerCrash):
        await process_incoming_message(
            msg1,
            session_factory=session_factory,
            topology=topology,
            settings=test_settings,
            handler=reserve_handler,
            before_commit_hook=crash_before_commit,
        )
    await conn1.close()

    # Verify rollback left zero partial DB state after crash
    async with session_factory() as db:
        item = await db.scalar(
            select(InventoryItem).where(
                InventoryItem.organization_id == org_id,
                InventoryItem.warehouse_id == wh_id,
                InventoryItem.product_id == prod_id,
            )
        )
        assert item is not None and item.reserved == 0 and item.available == 10
        assert await db.scalar(select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)) is None

    # Consumer 2 receives RabbitMQ redelivery and commits cleanly once
    conn2 = await aio_pika.connect_robust(test_settings.rabbitmq_url)
    ch2 = await conn2.channel()
    q2 = await ch2.declare_queue(test_settings.rabbitmq_queue, durable=True)
    msg2 = await _get_next_message(q2)
    assert msg2.redelivered is True

    await process_incoming_message(
        msg2,
        session_factory=session_factory,
        topology=topology,
        settings=test_settings,
        handler=reserve_handler,
    )
    await conn2.close()

    async with session_factory() as db:
        item = await db.scalar(
            select(InventoryItem).where(
                InventoryItem.organization_id == org_id,
                InventoryItem.warehouse_id == wh_id,
                InventoryItem.product_id == prod_id,
            )
        )
        assert item is not None and item.on_hand == 10 and item.reserved == 3 and item.available == 7
        reservations = (
            await db.scalars(
                select(InventoryReservation).where(
                    InventoryReservation.organization_id == org_id,
                    InventoryReservation.warehouse_id == wh_id,
                    InventoryReservation.product_id == prod_id,
                )
            )
        ).all()
        assert len(reservations) == 1
        movements = (
            await db.scalars(
                select(InventoryMovement).where(
                    InventoryMovement.organization_id == org_id,
                    InventoryMovement.warehouse_id == wh_id,
                    InventoryMovement.product_id == prod_id,
                    InventoryMovement.movement_type == "reserve",
                )
            )
        ).all()
        assert len(movements) == 1
        assert await db.scalar(select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)) is not None
