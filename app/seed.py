import asyncio
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import AsyncSessionLocal
from app.models import (
    ApiClient,
    IdempotencyRecord,
    InventoryItem,
    InventoryMovement,
    InventoryMovementType,
    InventoryReservation,
    Order,
    OrderAllocation,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    Organization,
    Payment,
    PaymentStatus,
    Product,
    ReservationStatus,
    Shipment,
    ShipmentStatus,
    User,
    UserRole,
    Warehouse,
    WarehouseDeliveryRegion,
    WarehouseStatus,
)
from app.security import hash_password

DEMO_PASSWORD = "RockfortDemoPassword123!"
DEMO_CLIENT_SECRET = "RockfortClientSecret123!"

ORG_SPECS = [
    ("Rockfort Alpha Retail", "rockfort-alpha", 4, 34),
    ("Rockfort Beta Logistics", "rockfort-beta", 3, 33),
    ("Rockfort Gamma Commerce", "rockfort-gamma", 3, 33),
]
REGIONS = ["US-EAST", "US-WEST", "EU-WEST", "IN-SOUTH"]
ORDERS_PER_ORG = 350  # 3 * 350 = 1,050 orders (>= 1,000 required)


async def seed_demo_data(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """Idempotently seed 3 orgs, 10 warehouses, 100 products, inventory, >=1,000 orders, payments, and shipments."""
    demo_pw_hash = hash_password(DEMO_PASSWORD)
    demo_secret_hash = hash_password(DEMO_CLIENT_SECRET)
    now = datetime.now(timezone.utc)

    async with session_factory() as db:
        # Super admin
        await db.execute(
            pg_insert(User)
            .values(
                organization_id=None,
                email="superadmin@rockfort.example.com",
                password_hash=demo_pw_hash,
                role=UserRole.SUPER_ADMIN.value,
                is_active=True,
            )
            .on_conflict_do_nothing(index_elements=["email"])
        )

        # 3 Organizations
        for org_name, slug, _, _ in ORG_SPECS:
            await db.execute(
                pg_insert(Organization)
                .values(name=org_name, slug=slug, is_active=True)
                .on_conflict_do_nothing(index_elements=["slug"])
            )
        await db.flush()

        orgs_by_slug = {
            org.slug: org
            for org in (
                await db.scalars(select(Organization).where(Organization.slug.in_([s for _, s, _, _ in ORG_SPECS])))
            ).all()
        }

        for org_idx, (_, slug, wh_count, prod_count) in enumerate(ORG_SPECS, start=1):
            org = orgs_by_slug[slug]

            # Org users & API client
            for email, role in (
                (f"admin@{slug}.example.com", UserRole.ORGANIZATION_ADMIN.value),
                (f"manager@{slug}.example.com", UserRole.WAREHOUSE_MANAGER.value),
            ):
                await db.execute(
                    pg_insert(User)
                    .values(
                        organization_id=org.id,
                        email=email,
                        password_hash=demo_pw_hash,
                        role=role,
                        is_active=True,
                    )
                    .on_conflict_do_nothing(index_elements=["email"])
                )
            await db.execute(
                pg_insert(ApiClient)
                .values(
                    organization_id=org.id,
                    name=f"{slug}-api-client",
                    client_id=f"client-{slug}",
                    secret_hash=demo_secret_hash,
                    is_active=True,
                )
                .on_conflict_do_nothing(index_elements=["client_id"])
            )

            # Warehouses + delivery regions
            for w_idx in range(1, wh_count + 1):
                code = f"WH-{org_idx}-{w_idx:02d}"
                await db.execute(
                    pg_insert(Warehouse)
                    .values(
                        organization_id=org.id,
                        code=code,
                        name=f"{org.name} Hub {w_idx}",
                        status=WarehouseStatus.ACTIVE.value,
                        priority=w_idx * 10,
                    )
                    .on_conflict_do_nothing(constraint="uq_warehouses_org_code")
                )
            await db.flush()

            warehouses = (
                await db.scalars(
                    select(Warehouse)
                    .where(Warehouse.organization_id == org.id, Warehouse.code.like(f"WH-{org_idx}-%"))
                    .order_by(Warehouse.priority.asc(), Warehouse.id.asc())
                )
            ).all()

            for w_pos, wh in enumerate(warehouses):
                assigned_regions = [REGIONS[w_pos % len(REGIONS)], REGIONS[(w_pos + 1) % len(REGIONS)]]
                # Ensure every org covers all regions via its primary warehouse as fallback
                if w_pos == 0:
                    assigned_regions = list(REGIONS)
                for reg_code in assigned_regions:
                    await db.execute(
                        pg_insert(WarehouseDeliveryRegion)
                        .values(organization_id=org.id, warehouse_id=wh.id, region_code=reg_code)
                        .on_conflict_do_nothing(constraint="uq_warehouse_delivery_regions_wh_region")
                    )

            # Products
            for p_idx in range(1, prod_count + 1):
                sku = f"SKU-{org_idx}-{p_idx:03d}"
                await db.execute(
                    pg_insert(Product)
                    .values(
                        organization_id=org.id,
                        sku=sku,
                        name=f"{org.name} Product {p_idx:03d}",
                        description=f"Seeded SKU {sku}",
                        is_active=True,
                    )
                    .on_conflict_do_nothing(constraint="uq_products_org_sku")
                )
            await db.flush()

            products = (
                await db.scalars(
                    select(Product)
                    .where(Product.organization_id == org.id, Product.sku.like(f"SKU-{org_idx}-%"))
                    .order_by(Product.id.asc())
                )
            ).all()

            # Inventory items (initial 1000 units per warehouse/product)
            for wh in warehouses:
                for prod in products:
                    await db.execute(
                        pg_insert(InventoryItem)
                        .values(
                            organization_id=org.id,
                            warehouse_id=wh.id,
                            product_id=prod.id,
                            on_hand=1000,
                            reserved=0,
                        )
                        .on_conflict_do_nothing(constraint="uq_inventory_warehouse_product")
                    )
            await db.flush()

            inv_items = {
                (item.warehouse_id, item.product_id): item
                for item in (
                    await db.scalars(
                        select(InventoryItem).where(InventoryItem.organization_id == org.id)
                    )
                ).all()
            }

            # Existing seeded orders check for idempotency
            existing_order_numbers = set(
                (
                    await db.scalars(
                        select(Order.order_number).where(
                            Order.organization_id == org.id,
                            Order.order_number.like(f"ORD-SEED-{org_idx}-%"),
                        )
                    )
                ).all()
            )

            reserved_increments: dict[tuple[int, int], int] = {}
            for o_idx in range(1, ORDERS_PER_ORG + 1):
                order_number = f"ORD-SEED-{org_idx}-{o_idx:04d}"
                if order_number in existing_order_numbers:
                    continue

                region = REGIONS[o_idx % len(REGIONS)]
                status_cycle = o_idx % 6
                if status_cycle == 0:
                    order_status = OrderStatus.ALLOCATED.value
                elif status_cycle == 1:
                    order_status = OrderStatus.PAYMENT_PENDING.value
                elif status_cycle == 2:
                    order_status = OrderStatus.PAID.value
                elif status_cycle == 3:
                    order_status = OrderStatus.SHIPPED.value
                elif status_cycle == 4:
                    order_status = OrderStatus.DELIVERED.value
                else:
                    order_status = OrderStatus.CANCELLED.value

                order = Order(
                    organization_id=org.id,
                    order_number=order_number,
                    external_reference=f"SEED-REF-{org_idx}-{o_idx:04d}",
                    delivery_region=region,
                    status=order_status,
                    idempotency_key=f"seed-idem-{org_idx}-{o_idx:04d}",
                    created_by_type="seed",
                    created_by_id=0,
                )
                db.add(order)
                await db.flush()

                db.add(
                    IdempotencyRecord(
                        organization_id=org.id,
                        scope="order_create",
                        idempotency_key=f"seed-idem-{org_idx}-{o_idx:04d}",
                        request_hash=f"{org_idx:02d}{o_idx:062d}"[:64],
                        order_id=order.id,
                    )
                )
                db.add(
                    OrderStatusHistory(
                        organization_id=org.id,
                        order_id=order.id,
                        from_status=None,
                        to_status=order_status,
                        reason="seeded_demo_order",
                        actor_type="seed",
                        actor_id=0,
                    )
                )

                # 1 or 2 items per order
                selected_prods = [products[o_idx % len(products)]]
                if o_idx % 2 == 0:
                    selected_prods.append(products[(o_idx + 1) % len(products)])

                target_wh = warehouses[0]
                is_active_res = order_status != OrderStatus.CANCELLED.value
                res_status = ReservationStatus.ACTIVE.value if is_active_res else ReservationStatus.RELEASED.value

                total_qty = 0
                for prod in selected_prods:
                    qty = (o_idx % 3) + 1
                    total_qty += qty
                    order_item = OrderItem(
                        organization_id=org.id,
                        order_id=order.id,
                        product_id=prod.id,
                        quantity=qty,
                    )
                    db.add(order_item)
                    await db.flush()

                    inv_item = inv_items[(target_wh.id, prod.id)]
                    reservation = InventoryReservation(
                        organization_id=org.id,
                        inventory_item_id=inv_item.id,
                        warehouse_id=target_wh.id,
                        product_id=prod.id,
                        reservation_key=f"seed:{order_number}:item:{order_item.id}",
                        quantity=qty,
                        status=res_status,
                        expires_at=now + timedelta(days=7) if is_active_res else None,
                        released_at=now if not is_active_res else None,
                    )
                    db.add(reservation)
                    await db.flush()

                    db.add(
                        OrderAllocation(
                            organization_id=org.id,
                            order_id=order.id,
                            order_item_id=order_item.id,
                            warehouse_id=target_wh.id,
                            product_id=prod.id,
                            reservation_id=reservation.id,
                            quantity=qty,
                        )
                    )
                    if is_active_res:
                        reserved_increments[(target_wh.id, prod.id)] = (
                            reserved_increments.get((target_wh.id, prod.id), 0) + qty
                        )

                if order_status in (
                    OrderStatus.PAYMENT_PENDING.value,
                    OrderStatus.PAID.value,
                    OrderStatus.SHIPPED.value,
                    OrderStatus.DELIVERED.value,
                ):
                    pay_status = (
                        PaymentStatus.DELAYED.value
                        if order_status == OrderStatus.PAYMENT_PENDING.value
                        else PaymentStatus.SUCCEEDED.value
                    )
                    db.add(
                        Payment(
                            organization_id=org.id,
                            order_id=order.id,
                            provider="fake_pay",
                            provider_reference=f"pay-{order_number.lower()}",
                            amount_cents=total_qty * 1000,
                            currency="USD",
                            status=pay_status,
                        )
                    )

                if order_status in (OrderStatus.SHIPPED.value, OrderStatus.DELIVERED.value):
                    ship_status = (
                        ShipmentStatus.DELIVERED.value
                        if order_status == OrderStatus.DELIVERED.value
                        else ShipmentStatus.DISPATCHED.value
                    )
                    db.add(
                        Shipment(
                            organization_id=org.id,
                            order_id=order.id,
                            provider="fake_ship",
                            tracking_number=f"TRK-{order_number}",
                            status=ship_status,
                        )
                    )

            for (wh_id, prod_id), delta in reserved_increments.items():
                inv_item = inv_items[(wh_id, prod_id)]
                inv_item.reserved += delta
                db.add(
                    InventoryMovement(
                        organization_id=org.id,
                        inventory_item_id=inv_item.id,
                        warehouse_id=wh_id,
                        product_id=prod_id,
                        movement_type=InventoryMovementType.RESERVE.value,
                        on_hand_delta=0,
                        reserved_delta=delta,
                        on_hand_after=inv_item.on_hand,
                        reserved_after=inv_item.reserved,
                        reason="seed_bulk_reservations",
                        reference_id=f"seed-org-{org_idx}",
                        actor_type="seed",
                        actor_id=0,
                    )
                )

        await db.commit()

        counts = {
            "organizations": int(await db.scalar(select(func.count(Organization.id))) or 0),
            "warehouses": int(await db.scalar(select(func.count(Warehouse.id))) or 0),
            "products": int(await db.scalar(select(func.count(Product.id))) or 0),
            "inventory_items": int(await db.scalar(select(func.count(InventoryItem.id))) or 0),
            "orders": int(await db.scalar(select(func.count(Order.id))) or 0),
            "order_items": int(await db.scalar(select(func.count(OrderItem.id))) or 0),
            "payments": int(await db.scalar(select(func.count(Payment.id))) or 0),
            "shipments": int(await db.scalar(select(func.count(Shipment.id))) or 0),
        }
        return counts


def main() -> None:
    counts = asyncio.run(seed_demo_data(AsyncSessionLocal))
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
