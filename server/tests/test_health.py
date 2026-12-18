from httpx import ASGITransport, AsyncClient

from app.main import app


async def test_live() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
