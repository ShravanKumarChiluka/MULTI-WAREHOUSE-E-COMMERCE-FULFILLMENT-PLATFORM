"""Add warehouses, delivery regions, products, and inventory tables.

Revision ID: 0003_warehouses_inventory
Revises: 0002_auth_tenancy
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "0003_warehouses_inventory"
down_revision: str | None = "0002_auth_tenancy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "warehouses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "code", name="uq_warehouses_org_code"),
        sa.CheckConstraint("priority >= 0", name="ck_warehouses_priority_non_negative"),
    )
    op.create_index("ix_warehouses_organization_id", "warehouses", ["organization_id"], unique=False)

    op.create_table(
        "warehouse_delivery_regions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("region_code", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("warehouse_id", "region_code", name="uq_warehouse_delivery_regions_wh_region"),
    )
    op.create_index(
        "ix_warehouse_delivery_regions_organization_id",
        "warehouse_delivery_regions",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_warehouse_delivery_regions_warehouse_id",
        "warehouse_delivery_regions",
        ["warehouse_id"],
        unique=False,
    )
    op.create_index(
        "ix_warehouse_delivery_regions_region_code",
        "warehouse_delivery_regions",
        ["region_code"],
        unique=False,
    )

    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "sku", name="uq_products_org_sku"),
    )
    op.create_index("ix_products_organization_id", "products", ["organization_id"], unique=False)

    op.create_table(
        "inventory_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("on_hand", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("warehouse_id", "product_id", name="uq_inventory_warehouse_product"),
        sa.CheckConstraint("on_hand >= 0", name="ck_inventory_on_hand_non_negative"),
        sa.CheckConstraint("reserved >= 0", name="ck_inventory_reserved_non_negative"),
        sa.CheckConstraint("reserved <= on_hand", name="ck_inventory_reserved_lte_on_hand"),
    )
    op.create_index("ix_inventory_items_organization_id", "inventory_items", ["organization_id"], unique=False)
    op.create_index("ix_inventory_items_warehouse_id", "inventory_items", ["warehouse_id"], unique=False)
    op.create_index("ix_inventory_items_product_id", "inventory_items", ["product_id"], unique=False)

    op.create_table(
        "inventory_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("inventory_item_id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("reservation_key", sa.String(length=128), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inventory_item_id"], ["inventory_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "organization_id",
            "reservation_key",
            "warehouse_id",
            "product_id",
            name="uq_inventory_reservations_org_key_wh_prod",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_inventory_reservations_quantity_positive"),
    )
    op.create_index(
        "ix_inventory_reservations_organization_id",
        "inventory_reservations",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_reservations_inventory_item_id",
        "inventory_reservations",
        ["inventory_item_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_reservations_warehouse_id",
        "inventory_reservations",
        ["warehouse_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_reservations_product_id",
        "inventory_reservations",
        ["product_id"],
        unique=False,
    )

    op.create_table(
        "inventory_movements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("inventory_item_id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("movement_type", sa.String(length=32), nullable=False),
        sa.Column("on_hand_delta", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved_delta", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("on_hand_after", sa.Integer(), nullable=False),
        sa.Column("reserved_after", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("reference_id", sa.String(length=128), nullable=True),
        sa.Column("actor_type", sa.String(length=32), nullable=True),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inventory_item_id"], ["inventory_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["warehouse_id"], ["warehouses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_inventory_movements_organization_id",
        "inventory_movements",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_inventory_item_id",
        "inventory_movements",
        ["inventory_item_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_warehouse_id",
        "inventory_movements",
        ["warehouse_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_movements_product_id",
        "inventory_movements",
        ["product_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_inventory_movements_product_id", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_warehouse_id", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_inventory_item_id", table_name="inventory_movements")
    op.drop_index("ix_inventory_movements_organization_id", table_name="inventory_movements")
    op.drop_table("inventory_movements")

    op.drop_index("ix_inventory_reservations_product_id", table_name="inventory_reservations")
    op.drop_index("ix_inventory_reservations_warehouse_id", table_name="inventory_reservations")
    op.drop_index("ix_inventory_reservations_inventory_item_id", table_name="inventory_reservations")
    op.drop_index("ix_inventory_reservations_organization_id", table_name="inventory_reservations")
    op.drop_table("inventory_reservations")

    op.drop_index("ix_inventory_items_product_id", table_name="inventory_items")
    op.drop_index("ix_inventory_items_warehouse_id", table_name="inventory_items")
    op.drop_index("ix_inventory_items_organization_id", table_name="inventory_items")
    op.drop_table("inventory_items")

    op.drop_index("ix_products_organization_id", table_name="products")
    op.drop_table("products")

    op.drop_index("ix_warehouse_delivery_regions_region_code", table_name="warehouse_delivery_regions")
    op.drop_index("ix_warehouse_delivery_regions_warehouse_id", table_name="warehouse_delivery_regions")
    op.drop_index("ix_warehouse_delivery_regions_organization_id", table_name="warehouse_delivery_regions")
    op.drop_table("warehouse_delivery_regions")

    op.drop_index("ix_warehouses_organization_id", table_name="warehouses")
    op.drop_table("warehouses")
