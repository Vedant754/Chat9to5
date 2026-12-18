"""Row-level security tests. They run against the real Postgres from infrastructure/ and
are skipped when it isn't reachable."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.session import dispose_engine, system_session, tenant_session

pytestmark = pytest.mark.integration


async def _db_available() -> bool:
    try:
        async with system_session() as s:
            await s.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        await dispose_engine()
        return False


async def _make_tenant(tid: uuid.UUID, slug: str) -> uuid.UUID:
    async with tenant_session(tid) as s:
        await s.execute(
            text("INSERT INTO tenants (id, slug, name) VALUES (:id, :slug, :slug)"),
            {"id": tid, "slug": slug},
        )
        src = (
            await s.execute(
                text(
                    "INSERT INTO sources (tenant_id, kind, name) "
                    "VALUES (:t, 'pdf', 'manuals') RETURNING id"
                ),
                {"t": tid},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO documents (tenant_id, source_id, external_id, content_hash) "
                "VALUES (:t, :s, 'doc-1', 'h')"
            ),
            {"t": tid, "s": src},
        )
    return src


@pytest.fixture
async def two_tenants():
    if not await _db_available():
        pytest.skip("Postgres not reachable; start infrastructure/ and run migrations")
    a, b = uuid.uuid4(), uuid.uuid4()
    src_a = await _make_tenant(a, f"t-{a.hex[:12]}")
    await _make_tenant(b, f"t-{b.hex[:12]}")
    yield a, b, src_a
    for tid in (a, b):
        async with tenant_session(tid) as s:
            await s.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tid})
    await dispose_engine()


async def test_tenant_sees_only_own_rows(two_tenants) -> None:
    a, b, _ = two_tenants
    async with tenant_session(a) as s:
        tenants = (await s.execute(text("SELECT id FROM tenants"))).scalars().all()
        docs = (await s.execute(text("SELECT tenant_id FROM documents"))).scalars().all()
    assert tenants == [a]
    assert docs and all(t == a for t in docs)


async def test_no_tenant_context_sees_nothing(two_tenants) -> None:
    async with system_session() as s:
        n = (await s.execute(text("SELECT count(*) FROM documents"))).scalar_one()
    assert n == 0


async def test_cannot_write_into_another_tenant(two_tenants) -> None:
    a, b, src_a = two_tenants
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(b) as s:
            await s.execute(
                text(
                    "INSERT INTO documents (tenant_id, source_id, external_id, content_hash) "
                    "VALUES (:t, :s, 'sneaky', 'h')"
                ),
                {"t": a, "s": src_a},
            )


async def test_tenant_setting_does_not_leak_across_transactions(two_tenants) -> None:
    a, _, _ = two_tenants
    async with tenant_session(a):
        pass
    # The same pooled connection is likely reused here; it must not still be scoped to A.
    async with system_session() as s:
        n = (await s.execute(text("SELECT count(*) FROM tenants"))).scalar_one()
    assert n == 0
