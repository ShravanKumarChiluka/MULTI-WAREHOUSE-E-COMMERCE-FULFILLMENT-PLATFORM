import asyncio
from dataclasses import dataclass

from app.models import PaymentStatus, ShipmentStatus


@dataclass(frozen=True)
class PaymentProviderResult:
    status: str
    provider_reference: str
    failure_reason: str | None = None


@dataclass(frozen=True)
class ShipmentProviderResult:
    status: str
    tracking_number: str
    failure_reason: str | None = None


def _resolve_outcome(explicit: str | None, external_reference: str | None, *, fail_token: str, delay_token: str) -> str:
    if explicit is not None:
        return explicit
    ref = (external_reference or "").upper()
    if fail_token in ref:
        return "failure"
    if delay_token in ref:
        return "delayed"
    return "success"


async def fake_charge_payment(
    *,
    order_number: str,
    amount_cents: int,
    external_reference: str | None = None,
    outcome: str | None = None,
) -> PaymentProviderResult:
    """Deterministic simulated payment provider; must be called with no DB transaction open."""
    await asyncio.sleep(0)
    resolved = _resolve_outcome(outcome, external_reference, fail_token="PAY_FAIL", delay_token="PAY_DELAY")
    reference = f"pay-{order_number.lower()}"
    if resolved == "failure":
        return PaymentProviderResult(
            status=PaymentStatus.FAILED.value,
            provider_reference=reference,
            failure_reason=f"payment_declined:{amount_cents}",
        )
    if resolved == "delayed":
        return PaymentProviderResult(
            status=PaymentStatus.DELAYED.value,
            provider_reference=reference,
            failure_reason=None,
        )
    return PaymentProviderResult(
        status=PaymentStatus.SUCCEEDED.value,
        provider_reference=reference,
        failure_reason=None,
    )


async def fake_create_shipment(
    *,
    order_number: str,
    delivery_region: str,
    external_reference: str | None = None,
    outcome: str | None = None,
) -> ShipmentProviderResult:
    """Deterministic simulated shipping provider; must be called with no DB transaction open."""
    await asyncio.sleep(0)
    resolved = _resolve_outcome(outcome, external_reference, fail_token="SHIP_FAIL", delay_token="SHIP_DELAY")
    tracking = f"TRK-{order_number}"
    if resolved == "failure":
        return ShipmentProviderResult(
            status=ShipmentStatus.FAILED.value,
            tracking_number=tracking,
            failure_reason=f"carrier_rejected:{delivery_region}",
        )
    if resolved == "delayed":
        return ShipmentProviderResult(
            status=ShipmentStatus.DELAYED.value,
            tracking_number=tracking,
            failure_reason=None,
        )
    return ShipmentProviderResult(
        status=ShipmentStatus.DISPATCHED.value,
        tracking_number=tracking,
        failure_reason=None,
    )
