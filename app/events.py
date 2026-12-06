from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_organization_id, require_roles
from app.models import FailedJob, FailedJobStatus, OutboxEvent, OutboxStatus, ProcessedEvent, UserRole
from app.schemas import FailedJobReplayResponse, FailedJobResponse, OutboxEventResponse, ProcessedEventResponse
from app.services.replay import replay_failed_job

router = APIRouter(prefix="/events", tags=["events"])


@router.get("/outbox", response_model=list[OutboxEventResponse])
async def list_outbox_events(
    status_filter: OutboxStatus | None = Query(default=None, alias="status"),
    event_type: str | None = Query(default=None),
    correlation_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[OutboxEventResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(OutboxEvent)
        .where(OutboxEvent.organization_id == organization_id)
        .order_by(OutboxEvent.id.desc())
        .limit(limit)
    )
    if status_filter is not None:
        stmt = stmt.where(OutboxEvent.status == status_filter.value)
    if event_type is not None:
        stmt = stmt.where(OutboxEvent.event_type == event_type.strip())
    if correlation_id is not None:
        stmt = stmt.where(OutboxEvent.correlation_id == correlation_id.strip())
    events = (await db.scalars(stmt)).all()
    return [OutboxEventResponse.model_validate(event) for event in events]


@router.get("/processed", response_model=list[ProcessedEventResponse])
async def list_processed_events(
    event_id: str | None = Query(default=None),
    correlation_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[ProcessedEventResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(ProcessedEvent)
        .where(ProcessedEvent.organization_id == organization_id)
        .order_by(ProcessedEvent.id.desc())
        .limit(limit)
    )
    if event_id is not None:
        stmt = stmt.where(ProcessedEvent.event_id == event_id.strip())
    if correlation_id is not None:
        stmt = stmt.where(ProcessedEvent.correlation_id == correlation_id.strip())
    events = (await db.scalars(stmt)).all()
    return [ProcessedEventResponse.model_validate(event) for event in events]


@router.get("/failed-jobs", response_model=list[FailedJobResponse])
async def list_failed_jobs(
    status_filter: FailedJobStatus | None = Query(default=None, alias="status"),
    event_id: str | None = Query(default=None),
    correlation_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[FailedJobResponse]:
    organization_id = require_organization_id(principal)
    stmt = (
        select(FailedJob)
        .where(FailedJob.organization_id == organization_id)
        .order_by(FailedJob.id.desc())
        .limit(limit)
    )
    if status_filter is not None:
        stmt = stmt.where(FailedJob.status == status_filter.value)
    if event_id is not None:
        stmt = stmt.where(FailedJob.event_id == event_id.strip())
    if correlation_id is not None:
        stmt = stmt.where(FailedJob.correlation_id == correlation_id.strip())
    jobs = (await db.scalars(stmt)).all()
    return [FailedJobResponse.model_validate(job) for job in jobs]


@router.get("/failed-jobs/{failed_job_id}", response_model=FailedJobResponse)
async def get_failed_job(
    failed_job_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> FailedJobResponse:
    organization_id = require_organization_id(principal)
    job = await db.scalar(
        select(FailedJob).where(FailedJob.id == failed_job_id, FailedJob.organization_id == organization_id)
    )
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Failed job not found")
    return FailedJobResponse.model_validate(job)


@router.post("/failed-jobs/{failed_job_id}/replay", response_model=FailedJobReplayResponse)
async def replay_failed_job_endpoint(
    failed_job_id: int,
    principal: Principal = Depends(
        require_roles(
            UserRole.SUPER_ADMIN.value,
            UserRole.ORGANIZATION_ADMIN.value,
            UserRole.WAREHOUSE_MANAGER.value,
        )
    ),
    db: AsyncSession = Depends(get_db),
) -> FailedJobReplayResponse:
    organization_id = require_organization_id(principal)
    return await replay_failed_job(db, failed_job_id=failed_job_id, organization_id=organization_id)
