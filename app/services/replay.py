from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FailedJob, FailedJobStatus
from app.schemas import EventEnvelope, FailedJobReplayResponse
from app.services.outbox import enqueue_outbox_event


async def replay_failed_job(
    db: AsyncSession,
    *,
    failed_job_id: int,
    organization_id: int | None = None,
) -> FailedJobReplayResponse:
    """Re-enqueue a dead-lettered failed job back into the transactional outbox."""
    stmt = select(FailedJob).where(FailedJob.id == failed_job_id).with_for_update()
    if organization_id is not None:
        stmt = stmt.where(FailedJob.organization_id == organization_id)

    job = await db.scalar(stmt)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Failed job not found")
    if job.status == FailedJobStatus.REPLAYED.value:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Failed job already replayed")

    envelope = EventEnvelope.model_validate(job.payload)
    replayed_outbox = enqueue_outbox_event(
        db,
        organization_id=job.organization_id,
        event_type=envelope.event_type,
        aggregate_type=envelope.aggregate_type,
        aggregate_id=envelope.aggregate_id,
        correlation_id=envelope.correlation_id,
        payload=envelope.payload,
        event_version=envelope.event_version,
    )
    job.status = FailedJobStatus.REPLAYED.value
    await db.commit()
    return FailedJobReplayResponse(
        failed_job_id=job.id,
        status=job.status,
        replayed_event_id=replayed_outbox.event_id,
        correlation_id=replayed_outbox.correlation_id,
    )
