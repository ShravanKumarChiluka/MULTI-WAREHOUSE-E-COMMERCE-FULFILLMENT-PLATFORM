from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.dependencies import Principal, get_current_principal, require_roles
from app.models import ApiClient, Organization, User, UserRole
from app.schemas import (
    ClientTokenRequest,
    LoginRequest,
    PrincipalResponse,
    RegisterRequest,
    TokenResponse,
    UserSummary,
)
from app.security import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(request: RegisterRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    existing_org = await db.scalar(
        select(Organization).where(
            or_(Organization.slug == request.organization_slug, Organization.name == request.organization_name)
        )
    )
    existing_user = await db.scalar(select(User).where(User.email == str(request.email).lower()))
    if existing_org is not None or existing_user is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organization or email already exists")

    organization = Organization(name=request.organization_name, slug=request.organization_slug)
    user = User(
        email=str(request.email).lower(),
        password_hash=hash_password(request.password),
        role=UserRole.ORGANIZATION_ADMIN.value,
        organization=organization,
    )
    db.add(user)
    try:
        await db.commit()
        await db.refresh(user)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organization or email already exists") from exc

    return TokenResponse(
        access_token=create_access_token(
            subject_type="user",
            subject_id=user.id,
            organization_id=user.organization_id,
            role=user.role,
        )
    )


@router.post("/login", response_model=TokenResponse)
async def login(request: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == str(request.email).lower(), User.is_active.is_(True)))
    if user is None or not verify_password(request.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    return TokenResponse(
        access_token=create_access_token(
            subject_type="user",
            subject_id=user.id,
            organization_id=user.organization_id,
            role=user.role,
        )
    )


@router.post("/client-token", response_model=TokenResponse)
async def client_token(request: ClientTokenRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    client = await db.scalar(
        select(ApiClient).where(ApiClient.client_id == request.client_id, ApiClient.is_active.is_(True))
    )
    if client is None or not verify_password(request.client_secret, client.secret_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid client credentials")
    return TokenResponse(
        access_token=create_access_token(
            subject_type="api_client",
            subject_id=client.id,
            organization_id=client.organization_id,
            role=UserRole.API_CLIENT.value,
        )
    )


@router.get("/me", response_model=PrincipalResponse)
async def me(principal: Principal = Depends(get_current_principal)) -> PrincipalResponse:
    return PrincipalResponse(
        subject_type=principal.subject_type,
        subject_id=principal.subject_id,
        organization_id=principal.organization_id,
        role=principal.role,
        email=principal.email,
    )


@router.get("/admin-check")
async def admin_check(
    principal: Principal = Depends(require_roles(UserRole.SUPER_ADMIN.value, UserRole.ORGANIZATION_ADMIN.value)),
) -> dict[str, str]:
    return {"status": "authorized", "role": principal.role}


@router.get("/organizations/{organization_id}/members", response_model=list[UserSummary])
async def organization_members(
    organization_id: int,
    principal: Principal = Depends(get_current_principal),
    db: AsyncSession = Depends(get_db),
) -> list[UserSummary]:
    if principal.role != UserRole.SUPER_ADMIN.value and principal.organization_id != organization_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization scope violation")
    users = (
        await db.scalars(select(User).where(User.organization_id == organization_id).order_by(User.id))
    ).all()
    return [UserSummary(id=user.id, email=user.email, role=user.role) for user in users]
