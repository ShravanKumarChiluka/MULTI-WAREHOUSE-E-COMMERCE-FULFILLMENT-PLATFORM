from app.main import app
from app.security import create_access_token, decode_access_token, hash_password, verify_password


def test_password_hash_round_trip() -> None:
    password = "correct horse battery staple"
    hashed = hash_password(password)

    assert hashed != password
    assert verify_password(password, hashed)
    assert not verify_password("wrong password", hashed)


def test_access_token_contains_tenant_claims() -> None:
    token = create_access_token(
        subject_type="user",
        subject_id=42,
        organization_id=7,
        role="organization_admin",
    )

    payload = decode_access_token(token)
    assert payload["sub"] == "42"
    assert payload["org"] == 7
    assert payload["role"] == "organization_admin"


def test_m2_auth_routes_are_registered() -> None:
    paths = {route.path for route in app.routes}
    assert {"/auth/register", "/auth/login", "/auth/client-token", "/auth/me"}.issubset(paths)
