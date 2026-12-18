"""Foundation schema: tenants, principals, sources, documents, chunks, row-level security.

Revision ID: 0001
Revises:
Create Date: 2026-12-18
"""

from alembic import op
from sqlalchemy import text

from app.core.config import get_settings

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Every table that holds tenant data. Each one gets the same RLS policy.
TENANT_TABLES = [
    "users",
    "groups",
    "group_members",
    "sources",
    "source_cursors",
    "ingestion_runs",
    "documents",
    "chunks",
]

# NULLIF handles both "never set" (NULL) and "reset after the transaction ended" (''),
# so a connection with no tenant set sees nothing.
CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    s = get_settings()
    dim = s.embedding_dim
    conn = op.get_bind()

    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    op.execute("""
    CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
    BEGIN NEW.updated_at = now(); RETURN NEW; END $$ LANGUAGE plpgsql;
    """)

    # ---------- tenants & principals ----------
    op.execute("""
    CREATE TABLE tenants (
        id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        slug          text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
        name          text NOT NULL,
        -- Goes up on every index write; part of retrieval cache keys so stale entries miss.
        index_version bigint NOT NULL DEFAULT 0,
        created_at    timestamptz NOT NULL DEFAULT now()
    )""")

    op.execute("""
    CREATE TABLE users (
        id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id    uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        external_id  text NOT NULL,              -- OIDC 'sub'
        email        text,
        display_name text,
        clearance    smallint NOT NULL DEFAULT 0, -- max document classification visible
        active       boolean NOT NULL DEFAULT true,
        created_at   timestamptz NOT NULL DEFAULT now(),
        UNIQUE (tenant_id, external_id),
        UNIQUE (id, tenant_id)
    )""")

    op.execute("""
    CREATE TABLE groups (
        id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        name       text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (tenant_id, name),
        UNIQUE (id, tenant_id)
    )""")

    op.execute("""
    CREATE TABLE group_members (
        tenant_id uuid NOT NULL,
        group_id  uuid NOT NULL,
        user_id   uuid NOT NULL,
        PRIMARY KEY (group_id, user_id),
        FOREIGN KEY (group_id, tenant_id) REFERENCES groups(id, tenant_id) ON DELETE CASCADE,
        FOREIGN KEY (user_id, tenant_id)  REFERENCES users(id, tenant_id)  ON DELETE CASCADE
    )""")

    # ---------- sources & incremental state ----------
    op.execute("""
    CREATE TABLE sources (
        id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id  uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        kind       text NOT NULL CHECK (kind IN ('postgres', 'jira', 'pdf')),
        name       text NOT NULL,
        config     jsonb NOT NULL DEFAULT '{}'::jsonb, -- connection refs only, never secrets
        enabled    boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (tenant_id, name),
        UNIQUE (id, tenant_id)
    )""")

    op.execute("""
    CREATE TABLE source_cursors (
        source_id  uuid PRIMARY KEY,
        tenant_id  uuid NOT NULL,
        cursor     jsonb NOT NULL DEFAULT '{}'::jsonb, -- watermark / LSN / JQL timestamp
        updated_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (source_id, tenant_id) REFERENCES sources(id, tenant_id) ON DELETE CASCADE
    )""")

    op.execute("""
    CREATE TABLE ingestion_runs (
        id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id   uuid NOT NULL,
        source_id   uuid NOT NULL,
        status      text NOT NULL DEFAULT 'running'
                    CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled')),
        stats       jsonb NOT NULL DEFAULT '{}'::jsonb,
        error       text,
        started_at  timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        FOREIGN KEY (source_id, tenant_id) REFERENCES sources(id, tenant_id) ON DELETE CASCADE
    )""")
    op.execute("CREATE INDEX ix_runs_source_started ON ingestion_runs (source_id, started_at DESC)")

    # ---------- documents & chunks ----------
    op.execute("""
    CREATE TABLE documents (
        id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id         uuid NOT NULL,
        source_id         uuid NOT NULL,
        external_id       text NOT NULL,   -- row PK / Jira key / object key
        title             text,
        uri               text,
        content_hash      text NOT NULL,   -- sha256 of normalized content
        acl_allow_users   text[] NOT NULL DEFAULT '{}',
        acl_allow_groups  text[] NOT NULL DEFAULT '{}',
        acl_deny_users    text[] NOT NULL DEFAULT '{}',
        classification    smallint NOT NULL DEFAULT 0,
        metadata          jsonb NOT NULL DEFAULT '{}'::jsonb,
        source_updated_at timestamptz,
        deleted_at        timestamptz,     -- tombstone; chunks are removed on delete
        created_at        timestamptz NOT NULL DEFAULT now(),
        updated_at        timestamptz NOT NULL DEFAULT now(),
        UNIQUE (source_id, external_id),
        UNIQUE (id, tenant_id),
        FOREIGN KEY (source_id, tenant_id) REFERENCES sources(id, tenant_id) ON DELETE CASCADE
    )""")
    op.execute("""
    CREATE TRIGGER trg_documents_updated_at BEFORE UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION set_updated_at()""")

    # ACL fields are copied onto every chunk so the vector search can filter on them in
    # the same query, with no join.
    op.execute(f"""
    CREATE TABLE chunks (
        id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id        uuid NOT NULL,
        document_id      uuid NOT NULL,
        chunk_index      integer NOT NULL,
        content          text NOT NULL,
        content_hash     text NOT NULL,
        embedding        vector({dim}),
        tsv              tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
        acl_allow_users  text[] NOT NULL DEFAULT '{{}}',
        acl_allow_groups text[] NOT NULL DEFAULT '{{}}',
        acl_deny_users   text[] NOT NULL DEFAULT '{{}}',
        classification   smallint NOT NULL DEFAULT 0,
        metadata         jsonb NOT NULL DEFAULT '{{}}'::jsonb, -- page, section, table flag...
        created_at       timestamptz NOT NULL DEFAULT now(),
        UNIQUE (document_id, chunk_index),
        FOREIGN KEY (document_id, tenant_id) REFERENCES documents(id, tenant_id) ON DELETE CASCADE
    )""")
    op.execute("CREATE INDEX ix_chunks_tenant ON chunks (tenant_id)")
    op.execute("CREATE INDEX ix_chunks_hash ON chunks (content_hash)")
    op.execute("CREATE INDEX ix_chunks_tsv ON chunks USING gin (tsv)")
    op.execute("CREATE INDEX ix_chunks_acl_groups ON chunks USING gin (acl_allow_groups)")
    op.execute("CREATE INDEX ix_chunks_acl_users ON chunks USING gin (acl_allow_users)")
    op.execute(
        "CREATE INDEX ix_chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops)"
    )

    # ---------- row-level security ----------
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.execute(f"""
    CREATE POLICY tenant_isolation ON tenants
        USING (id = {CURRENT_TENANT}) WITH CHECK (id = {CURRENT_TENANT})""")
    for t in TENANT_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
        CREATE POLICY tenant_isolation ON {t}
            USING (tenant_id = {CURRENT_TENANT})
            WITH CHECK (tenant_id = {CURRENT_TENANT})""")

    # ---------- application role (no superuser, so RLS applies) ----------
    app_user = s.db_app_user
    app_pw = s.db_app_password.get_secret_value()
    if not app_pw:
        raise RuntimeError("DB_APP_PASSWORD must be set before running migrations")
    ident = conn.execute(text("SELECT quote_ident(:u)"), {"u": app_user}).scalar_one()
    pw_lit = conn.execute(text("SELECT quote_literal(:p)"), {"p": app_pw}).scalar_one()
    exists = conn.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": app_user}
    ).scalar()
    verb = "ALTER" if exists else "CREATE"
    op.execute(
        f"{verb} ROLE {ident} WITH LOGIN PASSWORD {pw_lit} "
        "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {ident}")
    tables = ", ".join(["tenants", *TENANT_TABLES])
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO {ident}")


def downgrade() -> None:
    s = get_settings()
    conn = op.get_bind()
    ident = conn.execute(text("SELECT quote_ident(:u)"), {"u": s.db_app_user}).scalar_one()
    for t in [
        "chunks",
        "documents",
        "ingestion_runs",
        "source_cursors",
        "sources",
        "group_members",
        "groups",
        "users",
        "tenants",
    ]:
        op.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
    exists = conn.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": s.db_app_user}
    ).scalar()
    if exists:
        op.execute(f"REVOKE ALL ON SCHEMA public FROM {ident}")
        op.execute(f"DROP ROLE {ident}")
