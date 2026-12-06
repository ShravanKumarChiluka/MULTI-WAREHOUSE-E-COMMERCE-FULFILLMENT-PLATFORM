import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_minimal_ui_served_on_root_and_ui() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in ("/", "/ui"):
            resp = await client.get(path)
            assert resp.status_code == 200
            assert "text/html" in resp.headers.get("content-type", "")
            assert "Rockfort" in resp.text
            assert "/orders" in resp.text
