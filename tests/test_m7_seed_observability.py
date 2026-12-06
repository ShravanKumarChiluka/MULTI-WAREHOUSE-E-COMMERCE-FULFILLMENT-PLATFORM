import json
import logging
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db import get_db
from app.main import app
from app.models import (
    ApiClient,
    InventoryItem,
    Order,
    OrderItem,
    Organization,
    Payment,
    Product,
    Shipment,
    User,
    UserRole,
    Warehouse,
)
from app.observability import JsonLogFormatter, correlation_id_ctx
from app.security import hash_password
from app.seed import DEMO_CLIENT_SECRET, DEMO_PASSWORD, ORG_SPECS, seed_demo_data


@pytest.fixture
async def m7_session_factory():
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_size=10, max_overflow=5, pool_pre_ping=True)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield session_factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_m7_observability_endpoints_correlation_and_json_logs(m7_session_factory) -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        custom_corr = f"corr-{uuid4().hex[:12]}"
        health_resp = await client.get("/health", headers={"X-Correlation-ID": custom_corr})
        assert health_resp.status_code == 200
        assert health_resp.json() == {"status": "ok"}
        assert health_resp.headers.get("X-Correlation-ID") == custom_corr

        auto_corr_resp = await client.get("/health")
        assert auto_corr_resp.status_code == 200
        generated_corr = auto_corr_resp.headers.get("X-Correlation-ID")
        assert generated_corr and len(generated_corr) >= 8

        ready_resp = await client.get("/ready", headers={"X-Correlation-ID": f"ready-{uuid4().hex[:8]}"})
        assert ready_resp.status_code == 200, ready_resp.text
        ready_body = ready_resp.json()
        assert ready_body["status"] == "ready"
        assert ready_body["checks"] == {"postgres": "ok", "redis": "ok", "rabbitmq": "ok"}

        metrics_resp = await client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert "http_requests_total" in metrics_resp.text
        assert "http_request_duration_seconds" in metrics_resp.text

    formatter = JsonLogFormatter()
    token = correlation_id_ctx.set("ctx-corr-999")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="http_request",
            args=(),
            exc_info=None,
        )
        record.method = "GET"
        record.path = "/health"
        record.status_code = 200
        record.duration_ms = 1.25
        parsed = json.loads(formatter.format(record))
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "app.test"
        assert parsed["message"] == "http_request"
        assert parsed["correlation_id"] == "ctx-corr-999"
        assert parsed["method"] == "GET"
        assert parsed["path"] == "/health"
        assert parsed["status_code"] == 200
        assert parsed["duration_ms"] == 1.25
        assert "timestamp" in parsed
    finally:
        correlation_id_ctx.reset(token)


@pytest.mark.asyncio
async def test_m7_auth_rbac_and_tenant_isolation_live_postgres(m7_session_factory) -> None:
    created_org_ids: list[int] = []
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            slug_a = f"m7-a-{uuid4().hex[:8]}"
            slug_b = f"m7-b-{uuid4().hex[:8]}"
            pw = "StrongM7TestPassword123!"

            reg_a = await client.post(
                "/auth/register",
                json={
                    "organization_name": f"Org {slug_a}",
                    "organization_slug": slug_a,
                    "email": f"admin-{slug_a}@example.com",
                    "password": pw,
                },
            )
            assert reg_a.status_code == 201, reg_a.text
            token_a = reg_a.json()["access_token"]
            org_a_id = (await client.get("/auth/me", headers={"Authorization": f"Bearer {token_a}"})).json()[
                "organization_id"
            ]
            created_org_ids.append(org_a_id)

            reg_b = await client.post(
                "/auth/register",
                json={
                    "organization_name": f"Org {slug_b}",
                    "organization_slug": slug_b,
                    "email": f"admin-{slug_b}@example.com",
                    "password": pw,
                },
            )
            assert reg_b.status_code == 201, reg_b.text
            token_b = reg_b.json()["access_token"]
            org_b_id = (await client.get("/auth/me", headers={"Authorization": f"Bearer {token_b}"})).json()[
                "organization_id"
            ]
            created_org_ids.append(org_b_id)

            # Create warehouse_manager and api_client inside Org A
            manager_email = f"mgr-{slug_a}@example.com"
            client_id_str = f"client-{slug_a}"
            client_secret_str = "SecretM7Client123!"
            async with m7_session_factory() as db:
                db.add(
                    User(
                        organization_id=org_a_id,
                        email=manager_email,
                        password_hash=hash_password(pw),
                        role=UserRole.WAREHOUSE_MANAGER.value,
                        is_active=True,
                    )
                )
                db.add(
                    ApiClient(
                        organization_id=org_a_id,
                        name="M7 API Client",
                        client_id=client_id_str,
                        secret_hash=hash_password(client_secret_str),
                        is_active=True,
                    )
                )
                await db.commit()

            # Invalid credentials rejected
            bad_login = await client.post("/auth/login", json={"email": manager_email, "password": "wrong"})
            assert bad_login.status_code == 401
            bad_client = await client.post(
                "/auth/client-token", json={"client_id": client_id_str, "client_secret": "wrong"}
            )
            assert bad_client.status_code == 401

            # Valid logins and /auth/me inspection
            mgr_login = await client.post("/auth/login", json={"email": manager_email, "password": pw})
            assert mgr_login.status_code == 200
            mgr_token = mgr_login.json()["access_token"]
            mgr_me = await client.get("/auth/me", headers={"Authorization": f"Bearer {mgr_token}"})
            assert mgr_me.status_code == 200
            assert mgr_me.json()["role"] == UserRole.WAREHOUSE_MANAGER.value
            assert mgr_me.json()["organization_id"] == org_a_id

            cli_login = await client.post(
                "/auth/client-token", json={"client_id": client_id_str, "client_secret": client_secret_str}
            )
            assert cli_login.status_code == 200
            cli_token = cli_login.json()["access_token"]
            cli_me = await client.get("/auth/me", headers={"Authorization": f"Bearer {cli_token}"})
            assert cli_me.status_code == 200
            assert cli_me.json()["role"] == UserRole.API_CLIENT.value
            assert cli_me.json()["subject_type"] == "api_client"

            # RBAC: /auth/admin-check allows admin, denies warehouse_manager and api_client
            assert (await client.get("/auth/admin-check", headers={"Authorization": f"Bearer {token_a}"})).status_code == 200
            assert (await client.get("/auth/admin-check", headers={"Authorization": f"Bearer {mgr_token}"})).status_code == 403
            assert (await client.get("/auth/admin-check", headers={"Authorization": f"Bearer {cli_token}"})).status_code == 403

            # Cross-org member lookup blocked
            own_members = await client.get(
                f"/auth/organizations/{org_a_id}/members", headers={"Authorization": f"Bearer {token_a}"}
            )
            assert own_members.status_code == 200
            assert len(own_members.json()) == 2
            cross_members = await client.get(
                f"/auth/organizations/{org_b_id}/members", headers={"Authorization": f"Bearer {token_a}"}
            )
            assert cross_members.status_code == 403
    finally:
        if created_org_ids:
            async with m7_session_factory() as cleanup:
                await cleanup.execute(delete(Order).where(Order.organization_id.in_(created_org_ids)))
                await cleanup.execute(delete(Organization).where(Organization.id.in_(created_org_ids)))
                await cleanup.commit()


@pytest.mark.asyncio
async def test_m7_seed_idempotency_and_seeded_principals(m7_session_factory) -> None:
    counts_first = await seed_demo_data(m7_session_factory)
    counts_second = await seed_demo_data(m7_session_factory)

    assert counts_second == counts_first
    assert counts_first["organizations"] >= 3
    assert counts_first["warehouses"] >= 10
    assert counts_first["products"] >= 100
    assert counts_first["orders"] >= 1050
    assert counts_first["order_items"] >= 1575
    assert counts_first["inventory_items"] > 0
    assert counts_first["payments"] > 0
    assert counts_first["shipments"] > 0

    seeded_slugs = [slug for _, slug, _, _ in ORG_SPECS]
    async with m7_session_factory() as db:
        seeded_orgs = (await db.scalars(select(Organization).where(Organization.slug.in_(seeded_slugs)))).all()
        assert len(seeded_orgs) == 3
        org_ids = [org.id for org in seeded_orgs]
        assert (await db.scalar(select(func.count(Warehouse.id)).where(Warehouse.organization_id.in_(org_ids)))) == 10
        assert (await db.scalar(select(func.count(Product.id)).where(Product.organization_id.in_(org_ids)))) == 100
        assert (
            await db.scalar(
                select(func.count(Order.id)).where(
                    Order.organization_id.in_(org_ids), Order.order_number.like("ORD-SEED-%")
                )
            )
        ) == 1050
        assert (
            await db.scalar(select(func.count(OrderItem.id)).where(OrderItem.organization_id.in_(org_ids)))
        ) >= 1575
        assert (await db.scalar(select(func.count(InventoryItem.id)).where(InventoryItem.organization_id.in_(org_ids)))) > 0
        assert (await db.scalar(select(func.count(Payment.id)).where(Payment.organization_id.in_(org_ids)))) > 0
        assert (await db.scalar(select(func.count(Shipment.id)).where(Shipment.organization_id.in_(org_ids)))) > 0
        alpha_id = next(org.id for org in seeded_orgs if org.slug == "rockfort-alpha")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        super_resp = await client.post(
            "/auth/login", json={"email": "superadmin@rockfort.example.com", "password": DEMO_PASSWORD}
        )
        assert super_resp.status_code == 200
        super_token = super_resp.json()["access_token"]
        assert (
            await client.get("/auth/admin-check", headers={"Authorization": f"Bearer {super_token}"})
        ).status_code == 200
        assert (
            await client.get(
                f"/auth/organizations/{alpha_id}/members", headers={"Authorization": f"Bearer {super_token}"}
            )
        ).status_code == 200

        alpha_admin_resp = await client.post(
            "/auth/login", json={"email": "admin@rockfort-alpha.example.com", "password": DEMO_PASSWORD}
        )
        assert alpha_admin_resp.status_code == 200

        alpha_mgr_resp = await client.post(
            "/auth/login", json={"email": "manager@rockfort-alpha.example.com", "password": DEMO_PASSWORD}
        )
        assert alpha_mgr_resp.status_code == 200

        alpha_client_resp = await client.post(
            "/auth/client-token",
            json={"client_id": "client-rockfort-alpha", "client_secret": DEMO_CLIENT_SECRET},
        )
        assert alpha_client_resp.status_code == 200
