import asyncio
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db import get_db
from app.main import app
from app.models import (
    InventoryItem,
    InventoryReservation,
    Order,
    OrderStatus,
    Organization,
)
from app.schemas import OrderCreate, OrderItemCreate
from app.services.orders import compute_order_request_hash


def test_m4_routes_are_registered() -> None:
    paths = {route.path for route in app.routes}
    assert {"/orders", "/orders/{order_id}", "/orders/{order_id}/transition"}.issubset(paths)


def test_m4_schema_and_hash_determinism() -> None:
    req_a = OrderCreate(
        delivery_region=" us-east ",
        external_reference=" ext-1 ",
        items=[OrderItemCreate(product_id=2, quantity=3), OrderItemCreate(product_id=1, quantity=1)],
    )
    req_b = OrderCreate(
        delivery_region="US-EAST",
        external_reference="ext-1",
        items=[OrderItemCreate(product_id=1, quantity=1), OrderItemCreate(product_id=2, quantity=3)],
    )
    req_c = OrderCreate(
        delivery_region="US-EAST",
        external_reference="ext-1",
        items=[OrderItemCreate(product_id=1, quantity=2), OrderItemCreate(product_id=2, quantity=3)],
    )
    assert req_a.delivery_region == "US-EAST"
    assert compute_order_request_hash(req_a) == compute_order_request_hash(req_b)
    assert compute_order_request_hash(req_a) != compute_order_request_hash(req_c)

    with pytest.raises(ValidationError):
        OrderCreate(delivery_region="   ", items=[OrderItemCreate(product_id=1, quantity=1)])

    with pytest.raises(ValidationError):
        OrderCreate(
            delivery_region="US-EAST",
            items=[OrderItemCreate(product_id=1, quantity=1), OrderItemCreate(product_id=1, quantity=2)],
        )


async def _register_org(client: AsyncClient, tag: str) -> tuple[str, int]:
    slug = f"m4-{tag}-{uuid4().hex[:8]}"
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
async def pg_context():
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_size=25, max_overflow=10, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    created_org_ids: list[int] = []

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield session_factory, created_org_ids
    finally:
        app.dependency_overrides.pop(get_db, None)
        if created_org_ids:
            async with session_factory() as cleanup:
                # Delete orders first because order_items/allocations use RESTRICT on products/warehouses.
                await cleanup.execute(delete(Order).where(Order.organization_id.in_(created_org_ids)))
                await cleanup.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
                await cleanup.commit()
        await engine.dispose()


async def _create_warehouse_with_stock(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    code: str,
    priority: int,
    regions: list[str],
    product_id: int,
    stock: int,
    status_value: str = "active",
) -> int:
    wh = await client.post(
        "/warehouses",
        headers=headers,
        json={
            "code": code,
            "name": f"Warehouse {code}",
            "priority": priority,
            "status": status_value,
            "delivery_regions": regions,
        },
    )
    assert wh.status_code == 201, wh.text
    wh_id = wh.json()["id"]
    if stock > 0:
        adj = await client.post(
            "/inventory/adjust",
            headers=headers,
            json={"warehouse_id": wh_id, "product_id": product_id, "quantity_delta": stock, "reason": "seed"},
        )
        assert adj.status_code == 200, adj.text
    return wh_id


@pytest.mark.asyncio
async def test_order_idempotency_split_allocation_and_tenant_isolation(pg_context) -> None:
    session_factory, created_org_ids = pg_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "alpha")
        token_b, org_b = await _register_org(client, "beta")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        prod = (
            await client.post("/products", headers=headers_a, json={"sku": "SKU-M4-1", "name": "Widget"})
        ).json()
        prod_id = prod["id"]

        wh_low = await _create_warehouse_with_stock(
            client, headers_a, code="WH-LOW", priority=50, regions=["US-EAST"], product_id=prod_id, stock=10
        )
        wh_high = await _create_warehouse_with_stock(
            client, headers_a, code="WH-HIGH", priority=10, regions=["US-EAST"], product_id=prod_id, stock=4
        )
        wh_wrong_reg = await _create_warehouse_with_stock(
            client, headers_a, code="WH-EU", priority=1, regions=["EU-WEST"], product_id=prod_id, stock=50
        )
        wh_maint = await _create_warehouse_with_stock(
            client,
            headers_a,
            code="WH-MAINT",
            priority=5,
            regions=["US-EAST"],
            product_id=prod_id,
            stock=50,
            status_value="maintenance",
        )

        # Insufficient stock across eligible warehouses rolls back completely without partial allocation
        short_resp = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "idem-short"},
            json={"delivery_region": "us-east", "items": [{"product_id": prod_id, "quantity": 20}]},
        )
        assert short_resp.status_code == 409, short_resp.text

        # Deterministic split allocation across WH-HIGH (4) then WH-LOW (3)
        order_payload = {
            "delivery_region": "us-east",
            "external_reference": "EXT-100",
            "items": [{"product_id": prod_id, "quantity": 7}],
        }
        create_resp = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "idem-1"},
            json=order_payload,
        )
        assert create_resp.status_code == 201, create_resp.text
        order = create_resp.json()
        assert order["status"] == OrderStatus.ALLOCATED.value
        assert [(a["warehouse_id"], a["quantity"]) for a in order["allocations"]] == [
            (wh_high, 4),
            (wh_low, 3),
        ]
        assert [(h["from_status"], h["to_status"]) for h in order["status_history"]] == [
            (None, OrderStatus.PENDING.value),
            (OrderStatus.PENDING.value, OrderStatus.ALLOCATED.value),
        ]

        # Idempotent replay (same key, same payload) returns existing order without reserving twice
        replay_resp = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "idem-1"},
            json=order_payload,
        )
        assert replay_resp.status_code == 200, replay_resp.text
        assert replay_resp.json()["id"] == order["id"]
        assert replay_resp.json()["order_number"] == order["order_number"]

        # Conflict (same key, different payload)
        conflict_resp = await client.post(
            "/orders",
            headers={**headers_a, "Idempotency-Key": "idem-1"},
            json={
                "delivery_region": "US-EAST",
                "external_reference": "EXT-100",
                "items": [{"product_id": prod_id, "quantity": 8}],
            },
        )
        assert conflict_resp.status_code == 409

        # Cross-tenant isolation
        assert (await client.get(f"/orders/{order['id']}", headers=headers_b)).status_code == 404
        assert (
            await client.post(
                f"/orders/{order['id']}/transition",
                headers=headers_b,
                json={"to_status": "cancelled"},
            )
        ).status_code == 404

        # Verify stock balances in DB: WH-HIGH=0 avail, WH-LOW=7 avail, ineligible warehouses untouched
        async with session_factory() as session:
            items = (
                await session.scalars(
                    select(InventoryItem).where(
                        InventoryItem.organization_id == org_a,
                        InventoryItem.product_id == prod_id,
                    )
                )
            ).all()
            reserved_by_wh = {item.warehouse_id: item.reserved for item in items}
            assert reserved_by_wh[wh_high] == 4
            assert reserved_by_wh[wh_low] == 3
            assert reserved_by_wh[wh_wrong_reg] == 0
            assert reserved_by_wh[wh_maint] == 0


@pytest.mark.asyncio
async def test_order_state_machine_and_cancellation_releases_reservations(pg_context) -> None:
    session_factory, created_org_ids = pg_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token, org_id = await _register_org(client, "fsm")
        created_org_ids.append(org_id)
        headers = {"Authorization": f"Bearer {token}"}

        prod_id = (
            await client.post("/products", headers=headers, json={"sku": "SKU-FSM-1", "name": "FSM Item"})
        ).json()["id"]
        wh_id = await _create_warehouse_with_stock(
            client, headers, code="WH-FSM", priority=1, regions=["IN-SOUTH"], product_id=prod_id, stock=10
        )

        o1 = (
            await client.post(
                "/orders",
                headers={**headers, "Idempotency-Key": "fsm-1"},
                json={"delivery_region": "IN-SOUTH", "items": [{"product_id": prod_id, "quantity": 4}]},
            )
        ).json()

        # Invalid jump: allocated -> shipped
        bad = await client.post(
            f"/orders/{o1['id']}/transition",
            headers=headers,
            json={"to_status": "shipped"},
        )
        assert bad.status_code == 409

        # Cancel releases reservations atomically; terminal state blocks further transitions
        cancel = await client.post(
            f"/orders/{o1['id']}/transition",
            headers=headers,
            json={"to_status": "cancelled", "reason": "customer requested"},
        )
        assert cancel.status_code == 200, cancel.text
        assert cancel.json()["status"] == OrderStatus.CANCELLED.value
        assert cancel.json()["status_history"][-1]["from_status"] == OrderStatus.ALLOCATED.value
        assert cancel.json()["status_history"][-1]["to_status"] == OrderStatus.CANCELLED.value

        after_cancel = await client.post(
            f"/orders/{o1['id']}/transition",
            headers=headers,
            json={"to_status": "allocated"},
        )
        assert after_cancel.status_code == 409

        async with session_factory() as session:
            inv = await session.scalar(
                select(InventoryItem).where(
                    InventoryItem.organization_id == org_id,
                    InventoryItem.warehouse_id == wh_id,
                    InventoryItem.product_id == prod_id,
                )
            )
            assert inv is not None
            assert inv.reserved == 0
            assert inv.available == 10

            res = await session.get(InventoryReservation, o1["allocations"][0]["reservation_id"])
            assert res is not None and res.status == "released"

        # Valid full lifecycle: allocated -> payment_pending -> paid -> shipped -> delivered
        o2 = (
            await client.post(
                "/orders",
                headers={**headers, "Idempotency-Key": "fsm-2"},
                json={"delivery_region": "IN-SOUTH", "items": [{"product_id": prod_id, "quantity": 2}]},
            )
        ).json()
        for next_status in ("payment_pending", "paid", "shipped", "delivered"):
            tr = await client.post(
                f"/orders/{o2['id']}/transition",
                headers=headers,
                json={"to_status": next_status},
            )
            assert tr.status_code == 200, tr.text
            assert tr.json()["status"] == next_status

        assert (
            await client.post(
                f"/orders/{o2['id']}/transition",
                headers=headers,
                json={"to_status": "cancelled"},
            )
        ).status_code == 409


@pytest.mark.asyncio
async def test_concurrent_duplicate_idempotency_and_stock_safety(pg_context) -> None:
    session_factory, created_org_ids = pg_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token, org_id = await _register_org(client, "conc")
        created_org_ids.append(org_id)
        headers = {"Authorization": f"Bearer {token}"}

        prod_id = (
            await client.post("/products", headers=headers, json={"sku": "SKU-CONC", "name": "Conc Item"})
        ).json()["id"]
        wh_id = await _create_warehouse_with_stock(
            client, headers, code="WH-CONC", priority=1, regions=["US-WEST"], product_id=prod_id, stock=5
        )

        # 10 simultaneous identical requests with the same Idempotency-Key reserve only once (qty=3)
        payload = {"delivery_region": "US-WEST", "items": [{"product_id": prod_id, "quantity": 3}]}

        async def send_duplicate():
            return await client.post("/orders", headers={**headers, "Idempotency-Key": "race-idem"}, json=payload)

        dup_responses = await asyncio.gather(*(send_duplicate() for _ in range(10)))
        assert all(r.status_code in (200, 201) for r in dup_responses), [r.status_code for r in dup_responses]
        order_ids = {r.json()["id"] for r in dup_responses}
        assert len(order_ids) == 1

        # 10 simultaneous distinct orders of qty=1 compete for the remaining 2 units -> exactly 2 succeed
        async def send_competing(idx: int) -> int:
            r = await client.post(
                "/orders",
                headers={**headers, "Idempotency-Key": f"compete-{idx}"},
                json={"delivery_region": "US-WEST", "items": [{"product_id": prod_id, "quantity": 1}]},
            )
            return r.status_code

        comp_statuses = await asyncio.gather(*(send_competing(i) for i in range(10)))
        assert comp_statuses.count(201) == 2
        assert comp_statuses.count(409) == 8

        async with session_factory() as session:
            inv = await session.scalar(
                select(InventoryItem).where(
                    InventoryItem.organization_id == org_id,
                    InventoryItem.warehouse_id == wh_id,
                    InventoryItem.product_id == prod_id,
                )
            )
            assert inv is not None
            assert inv.on_hand == 5
            assert inv.reserved == 5
            assert inv.available == 0
