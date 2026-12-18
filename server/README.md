# Chat9to5 server

Multi-tenant, ACL-aware incremental RAG backend (FastAPI + LangGraph + Postgres/pgvector + Redis).

## Run locally

```powershell
# 1. Infrastructure (Postgres on host port 5433, Redis on 6379)
cd ..\infrastructure; docker compose up -d

# 2. Python env
cd ..\server; python -m venv .venv; .\.venv\Scripts\pip install -e ".[dev]"

# 3. Config: copy .env.example to .env; DB_ADMIN_PASSWORD = POSTGRES_PASSWORD from infrastructure/.env
# 4. Schema + app role
.\.venv\Scripts\alembic upgrade head

# 5. Tests and API
.\.venv\Scripts\python -m pytest -v
.\.venv\Scripts\uvicorn app.main:app --reload
```

## Tenant isolation

Every tenant table has a Postgres row-level security policy on `app.tenant_id`. The API
connects as `chat9to5_app`, a non-superuser so the policies apply, and reads or writes tenant
data only through `app.db.session.tenant_session(tenant_id)`. `tests/test_tenant_isolation.py`
proves cross-tenant reads and writes are blocked.
