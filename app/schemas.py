from pydantic import BaseModel, ConfigDict, EmailStr, Field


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
