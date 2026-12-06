from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db import get_db
from app.schemas import WebhookPayload, WebhookResponse
from app.services.webhooks import process_provider_webhook, verify_webhook_signature

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/{provider}", response_model=WebhookResponse)
async def receive_provider_webhook(
    provider: str,
    request: Request,
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    db: AsyncSession = Depends(get_db),
) -> WebhookResponse:
    if provider not in ("payment", "shipping"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown webhook provider")

    raw_body = await request.body()
    settings = get_settings()
    if not verify_webhook_signature(raw_body, x_webhook_signature, settings.webhook_hmac_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature")

    try:
        payload = WebhookPayload.model_validate_json(raw_body)
    except ValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.errors()) from exc

    return await process_provider_webhook(
        db,
        provider=provider,
        payload=payload,
        correlation_id=x_correlation_id.strip() if x_correlation_id and x_correlation_id.strip() else None,
    )
