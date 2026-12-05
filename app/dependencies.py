from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models import ApiClient, User, UserRole
from app.security import decode_access_token

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    subject_type: str
    subject_id: int
    organization_id: int | None
    role: str
    email: str | None


async def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Bearer token required")
    try:
        payload = decode_access_token(credentials.credentials)
        subject_id = int(payload["sub"])
        subject_type = payload["typ"]
    except (KeyError, TypeError, ValueError, jwt.InvalidTokenError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token") from exc

    if subject_type == "user":
        principal = await db.scalar(select(User).where(User.id == subject_id, User.is_active.is_(True)))
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User is inactive or missing")
        organization_id = principal.organization_id
        role = principal.role
        email = principal.email
    elif subject_type == "api_client":
        principal = await db.scalar(select(ApiClient).where(ApiClient.id == subject_id, ApiClient.is_active.is_(True)))
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API client is inactive or missing")
        organization_id = principal.organization_id
        role = UserRole.API_CLIENT.value
        email = None
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject")

    return Principal(subject_type, subject_id, organization_id, role, email)


def require_roles(*roles: str):
    async def dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        if principal.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")
        return principal

    return dependency


def require_organization_id(principal: Principal) -> int:
    if principal.organization_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization scope required")
    return principal.organization_id
