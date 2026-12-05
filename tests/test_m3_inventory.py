import asyncio
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db import get_db
from app.main import app
from app.models import (
    ApiClient,
    InventoryItem,
    InventoryMovement,
    InventoryReservation,
    Organization,
    UserRole,
)
from app.schemas import InventoryAdjustRequest, InventoryReserveRequest, WarehouseCreate
from app.security import create_access_token, hash_password


def test_m3_routes_are_registered() -> None:
    paths = {route.path for route in app.routes}
    expected = {
        "/warehouses",
        "/warehouses/{warehouse_id}",
        "/warehouses/{warehouse_id}/regions",
        "/products",
        "/products/{product_id}",
        "/inventory",
        "/inventory/movements",
        "/inventory/reservations",
        "/inventory/adjust",
        "/inventory/reserve",
        "/inventory/reservations/{reservation_id}/release",
    }
    assert expected.issubset(paths)


def test_m3_schema_validation_and_normalization() -> None:
    warehouse = WarehouseCreate(
        code="wh-east-1",
        name="East Hub",
        delivery_regions=["us-east", " US-EAST ", "ca-east"],
    )
    assert warehouse.delivery_regions == ["US-EAST", "CA-EAST"]

    with pytest.raises(ValidationError):
        WarehouseCreate(code="wh-bad", name="Bad", delivery_regions=["   "])

    with pytest.raises(ValidationError):
        InventoryAdjustRequest(warehouse_id=1, product_id=1, quantity_delta=0)

    with pytest.raises(ValidationError):
        InventoryReserveRequest(warehouse_id=1, product_id=1, quantity=0)


async def _register_org(client: AsyncClient, tag: str) -> tuple[str, int]:
    slug = f"m3-{tag}-{uuid4().hex[:8]}"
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
    assert me.status_code == 200, me.text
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
                await cleanup.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
                await cleanup.commit()
        await engine.dispose()


@pytest.mark.asyncio
async def test_warehouse_product_inventory_lifecycle_and_constraints(pg_context) -> None:
    session_factory, created_org_ids = pg_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token_a, org_a = await _register_org(client, "alpha")
        token_b, org_b = await _register_org(client, "beta")
        created_org_ids.extend([org_a, org_b])
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # Create & update warehouse + delivery regions
        wh_resp = await client.post(
            "/warehouses",
            headers=headers_a,
            json={
                "code": "wh-hyd-1",
                "name": "Hyderabad Hub",
                "priority": 10,
                "delivery_regions": ["in-south", "in-west", "IN-SOUTH"],
            },
        )
        assert wh_resp.status_code == 201, wh_resp.text
        wh = wh_resp.json()
        assert wh["code"] == "WH-HYD-1"
        assert wh["delivery_regions"] == ["IN-SOUTH", "IN-WEST"]

        wh_filter = await client.get("/warehouses", headers=headers_a, params={"region_code": "in-south"})
        assert wh_filter.status_code == 200
        assert len(wh_filter.json()) == 1

        wh_regions = await client.put(
            f"/warehouses/{wh['id']}/regions",
            headers=headers_a,
            json={"delivery_regions": ["in-south", "in-central"]},
        )
        assert wh_regions.status_code == 200, wh_regions.text
        assert wh_regions.json()["delivery_regions"] == ["IN-CENTRAL", "IN-SOUTH"]

        # Create product & verify duplicate SKU conflict
        prod_resp = await client.post(
            "/products",
            headers=headers_a,
            json={"sku": "sku-box-01", "name": "Packing Box", "description": "Corrugated"},
        )
        assert prod_resp.status_code == 201, prod_resp.text
        prod = prod_resp.json()
        assert prod["sku"] == "SKU-BOX-01"

        dup_prod = await client.post(
            "/products",
            headers=headers_a,
            json={"sku": "SKU-BOX-01", "name": "Duplicate"},
        )
        assert dup_prod.status_code == 409

        # Cross-tenant isolation: Org B cannot read or mutate Org A resources
        assert (await client.get(f"/warehouses/{wh['id']}", headers=headers_b)).status_code == 404
        assert (await client.get(f"/products/{prod['id']}", headers=headers_b)).status_code == 404
        assert (
            await client.post(
                "/inventory/adjust",
                headers=headers_b,
                json={"warehouse_id": wh["id"], "product_id": prod["id"], "quantity_delta": 5},
            )
        ).status_code == 404

        # Role enforcement: API client cannot create warehouses or adjust stock, but can reserve/release
        async with session_factory() as session:
            api_client = ApiClient(
                organization_id=org_a,
                name="Order Worker",
                client_id=f"client-{uuid4().hex[:8]}",
                secret_hash=hash_password("client-secret-123"),
            )
            session.add(api_client)
            await session.commit()
            await session.refresh(api_client)
            api_token = create_access_token(
                subject_type="api_client",
                subject_id=api_client.id,
                organization_id=org_a,
                role=UserRole.API_CLIENT.value,
            )
        headers_api = {"Authorization": f"Bearer {api_token}"}
        assert (
            await client.post(
                "/warehouses",
                headers=headers_api,
                json={"code": "wh-denied", "name": "Denied"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/inventory/adjust",
                headers=headers_api,
                json={"warehouse_id": wh["id"], "product_id": prod["id"], "quantity_delta": 1},
            )
        ).status_code == 403

        # Stock adjustments, negative guard, reserve, idempotent reserve, release
        adj1 = await client.post(
            "/inventory/adjust",
            headers=headers_a,
            json={"warehouse_id": wh["id"], "product_id": prod["id"], "quantity_delta": 10, "reason": "initial"},
        )
        assert adj1.status_code == 200, adj1.text
        assert adj1.json()["on_hand"] == 10
        assert adj1.json()["available"] == 10

        adj_neg = await client.post(
            "/inventory/adjust",
            headers=headers_a,
            json={"warehouse_id": wh["id"], "product_id": prod["id"], "quantity_delta": -11},
        )
        assert adj_neg.status_code == 409

        res1 = await client.post(
            "/inventory/reserve",
            headers=headers_api,
            json={
                "warehouse_id": wh["id"],
                "product_id": prod["id"],
                "quantity": 6,
                "reservation_key": "order-100",
            },
        )
        assert res1.status_code == 201, res1.text
        res_id = res1.json()["id"]

        # Idempotent replay returns same reservation without double-reserving
        res1_replay = await client.post(
            "/inventory/reserve",
            headers=headers_api,
            json={
                "warehouse_id": wh["id"],
                "product_id": prod["id"],
                "quantity": 6,
                "reservation_key": "order-100",
            },
        )
        assert res1_replay.status_code == 201
        assert res1_replay.json()["id"] == res_id

        # Conflicting quantity for same reservation key fails
        res1_conflict = await client.post(
            "/inventory/reserve",
            headers=headers_api,
            json={
                "warehouse_id": wh["id"],
                "product_id": prod["id"],
                "quantity": 2,
                "reservation_key": "order-100",
            },
        )
        assert res1_conflict.status_code == 409

        # Adjustment below reserved quantity is rejected
        adj_below_reserved = await client.post(
            "/inventory/adjust",
            headers=headers_a,
            json={"warehouse_id": wh["id"], "product_id": prod["id"], "quantity_delta": -5},
        )
        assert adj_below_reserved.status_code == 409

        # Release reservation restores available stock; second release returns 409
        rel1 = await client.post(
            f"/inventory/reservations/{res_id}/release",
            headers=headers_api,
            json={"reason": "order cancelled"},
        )
        assert rel1.status_code == 200, rel1.text
        assert rel1.json()["status"] == "released"
        assert (
            await client.post(f"/inventory/reservations/{res_id}/release", headers=headers_api)
        ).status_code == 409

        inv_list = await client.get("/inventory", headers=headers_a, params={"warehouse_id": wh["id"]})
        assert inv_list.status_code == 200
        assert inv_list.json()[0]["on_hand"] == 10
        assert inv_list.json()[0]["reserved"] == 0
        assert inv_list.json()[0]["available"] == 10

        movements = await client.get("/inventory/movements", headers=headers_a, params={"warehouse_id": wh["id"]})
        assert movements.status_code == 200
        assert [m["movement_type"] for m in movements.json()] == ["release", "reserve", "adjustment"]

        # Verify PostgreSQL CHECK constraint blocks negative/over-reserved values directly at DB level
        async with session_factory() as raw_session:
            with pytest.raises(IntegrityError):
                await raw_session.execute(
                    text("UPDATE inventory_items SET reserved = on_hand + 1 WHERE warehouse_id = :wh"),
                    {"wh": wh["id"]},
                )
            await raw_session.rollback()
            with pytest.raises(IntegrityError):
                await raw_session.execute(
                    text("UPDATE inventory_items SET on_hand = -1 WHERE warehouse_id = :wh"),
                    {"wh": wh["id"]},
                )
            await raw_session.rollback()


@pytest.mark.asyncio
async def test_concurrent_reservations_cannot_oversell(pg_context) -> None:
    session_factory, created_org_ids = pg_context
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        token, org_id = await _register_org(client, "concurrency")
        created_org_ids.append(org_id)
        headers = {"Authorization": f"Bearer {token}"}

        wh_id = (
            await client.post(
                "/warehouses",
                headers=headers,
                json={"code": "wh-conc-1", "name": "Concurrency Hub", "delivery_regions": ["US-WEST"]},
            )
        ).json()["id"]
        prod_id = (
            await client.post(
                "/products",
                headers=headers,
                json={"sku": "sku-conc-1", "name": "Limited Item"},
            )
        ).json()["id"]

        adj = await client.post(
            "/inventory/adjust",
            headers=headers,
            json={"warehouse_id": wh_id, "product_id": prod_id, "quantity_delta": 5, "reason": "seed"},
        )
        assert adj.status_code == 200

        async def attempt_reserve(idx: int) -> int:
            resp = await client.post(
                "/inventory/reserve",
                headers=headers,
                json={
                    "warehouse_id": wh_id,
                    "product_id": prod_id,
                    "quantity": 1,
                    "reservation_key": f"conc-{idx}",
                },
            )
            return resp.status_code

        statuses = await asyncio.gather(*(attempt_reserve(i) for i in range(20)))
        assert statuses.count(201) == 5
        assert statuses.count(409) == 15

        async with session_factory() as verify_session:
            item = await verify_session.scalar(
                select(InventoryItem).where(
                    InventoryItem.organization_id == org_id,
                    InventoryItem.warehouse_id == wh_id,
                    InventoryItem.product_id == prod_id,
                )
            )
            assert item is not None
            assert item.on_hand == 5
            assert item.reserved == 5
            assert item.available == 0

            reservations = (
                await verify_session.scalars(
                    select(InventoryReservation).where(
                        InventoryReservation.organization_id == org_id,
                        InventoryReservation.warehouse_id == wh_id,
                        InventoryReservation.product_id == prod_id,
                    )
                )
            ).all()
            assert len(reservations) == 5
            assert sum(r.quantity for r in reservations) == 5

            reserve_movements = (
                await verify_session.scalars(
                    select(InventoryMovement).where(
                        InventoryMovement.organization_id == org_id,
                        InventoryMovement.warehouse_id == wh_id,
                        InventoryMovement.product_id == prod_id,
                        InventoryMovement.movement_type == "reserve",
                    )
                )
            ).all()
            assert len(reserve_movements) == 5
