from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models import OrderStatus, WarehouseStatus


class RegisterRequest(BaseModel):
    organization_name: str = Field(min_length=2, max_length=150)
    organization_slug: str = Field(pattern=r"^[a-z0-9-]+$", min_length=2, max_length=80)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ClientTokenRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=100)
    client_secret: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class PrincipalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    subject_type: str
    subject_id: int
    organization_id: int | None
    role: str
    email: str | None = None


class UserSummary(BaseModel):
    id: int
    email: EmailStr
    role: str


def _normalize_regions(regions: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for region in regions:
        cleaned = region.strip().upper()
        if not cleaned:
            raise ValueError("Delivery region codes must not be blank")
        if len(cleaned) > 64:
            raise ValueError("Delivery region code exceeds 64 characters")
        if cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


class WarehouseCreate(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=2, max_length=150)
    status: WarehouseStatus = WarehouseStatus.ACTIVE
    priority: int = Field(default=100, ge=0)
    delivery_regions: list[str] = Field(default_factory=list)

    @field_validator("delivery_regions")
    @classmethod
    def validate_regions(cls, value: list[str]) -> list[str]:
        return _normalize_regions(value)


class WarehouseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=150)
    status: WarehouseStatus | None = None
    priority: int | None = Field(default=None, ge=0)
    delivery_regions: list[str] | None = None

    @field_validator("delivery_regions")
    @classmethod
    def validate_regions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return _normalize_regions(value)


class WarehouseRegionsUpdate(BaseModel):
    delivery_regions: list[str]

    @field_validator("delivery_regions")
    @classmethod
    def validate_regions(cls, value: list[str]) -> list[str]:
        return _normalize_regions(value)


class WarehouseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    code: str
    name: str
    status: str
    priority: int
    delivery_regions: list[str]
    created_at: datetime


class ProductCreate(BaseModel):
    sku: str = Field(min_length=2, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool = True


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    sku: str
    name: str
    description: str | None
    is_active: bool
    created_at: datetime


class InventoryAdjustRequest(BaseModel):
    warehouse_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    quantity_delta: int
    reason: str | None = Field(default=None, max_length=255)
    reference_id: str | None = Field(default=None, max_length=128)

    @field_validator("quantity_delta")
    @classmethod
    def validate_non_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("quantity_delta must be non-zero")
        return value


class InventoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    warehouse_id: int
    product_id: int
    on_hand: int
    reserved: int
    available: int
    updated_at: datetime


class InventoryReserveRequest(BaseModel):
    warehouse_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0)
    reservation_key: str | None = Field(default=None, min_length=1, max_length=128)
    reason: str | None = Field(default=None, max_length=255)


class InventoryReleaseRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=255)


class InventoryReservationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    inventory_item_id: int
    warehouse_id: int
    product_id: int
    reservation_key: str
    quantity: int
    status: str
    created_at: datetime
    released_at: datetime | None


class InventoryMovementResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    inventory_item_id: int
    warehouse_id: int
    product_id: int
    movement_type: str
    on_hand_delta: int
    reserved_delta: int
    on_hand_after: int
    reserved_after: int
    reason: str | None
    reference_id: str | None
    actor_type: str | None
    actor_id: int | None
    created_at: datetime


class OrderItemCreate(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0)


class OrderCreate(BaseModel):
    delivery_region: str = Field(min_length=1, max_length=64)
    external_reference: str | None = Field(default=None, max_length=128)
    items: list[OrderItemCreate] = Field(min_length=1)

    @field_validator("delivery_region")
    @classmethod
    def normalize_delivery_region(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("delivery_region must not be blank")
        return cleaned

    @field_validator("external_reference")
    @classmethod
    def normalize_external_reference(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("items")
    @classmethod
    def validate_unique_products(cls, value: list[OrderItemCreate]) -> list[OrderItemCreate]:
        seen: set[int] = set()
        for item in value:
            if item.product_id in seen:
                raise ValueError(f"Duplicate product_id {item.product_id} in order items")
            seen.add(item.product_id)
        return value


class OrderTransitionRequest(BaseModel):
    to_status: OrderStatus
    reason: str | None = Field(default=None, max_length=255)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    quantity: int


class OrderAllocationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_item_id: int
    warehouse_id: int
    product_id: int
    reservation_id: int
    quantity: int
    created_at: datetime


class OrderStatusHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    from_status: str | None
    to_status: str
    reason: str | None
    actor_type: str | None
    actor_id: int | None
    created_at: datetime


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    order_number: str
    external_reference: str | None
    delivery_region: str
    status: str
    idempotency_key: str | None
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemResponse]
    allocations: list[OrderAllocationResponse]
    status_history: list[OrderStatusHistoryResponse]


class EventEnvelope(BaseModel):
    event_id: str
    event_type: str
    event_version: int = Field(default=1, ge=1)
    occurred_at: datetime
    correlation_id: str
    organization_id: int
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]


class OutboxEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    event_id: str
    event_type: str
    event_version: int
    aggregate_type: str
    aggregate_id: str
    correlation_id: str
    routing_key: str
    payload: dict[str, Any]
    status: str
    publish_attempts: int
    last_error: str | None
    created_at: datetime
    published_at: datetime | None


class ProcessedEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    consumer_name: str
    event_id: str
    event_type: str
    correlation_id: str
    processed_at: datetime


class FailedJobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    event_id: str
    event_type: str
    consumer_name: str
    queue_name: str
    correlation_id: str
    payload: dict[str, Any]
    attempts: int
    error_message: str
    status: str
    created_at: datetime


class FulfillmentActionRequest(BaseModel):
    outcome: Literal["success", "failure", "delayed"] | None = None


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    order_id: int
    provider: str
    provider_reference: str | None
    amount_cents: int
    currency: str
    status: str
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime


class ShipmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    order_id: int
    provider: str
    tracking_number: str | None
    status: str
    failure_reason: str | None
    created_at: datetime
    updated_at: datetime


class ReservationExpiryResponse(BaseModel):
    expired_reservation_ids: list[int]
    expired_count: int


class WebhookPayload(BaseModel):
    webhook_event_id: str = Field(min_length=1, max_length=128)
    event_type: Literal[
        "payment.succeeded",
        "payment.failed",
        "shipment.dispatched",
        "shipment.delivered",
        "shipment.failed",
    ]
    order_id: int = Field(gt=0)
    provider_reference: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=255)


class WebhookResponse(BaseModel):
    status: str
    webhook_event_id: str
    order_id: int | None = None
    order_status: str | None = None


class FailedJobReplayResponse(BaseModel):
    failed_job_id: int
    status: str
    replayed_event_id: str
    correlation_id: str
