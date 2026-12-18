from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, loaded from environment variables or server/.env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: str = "local"

    # Postgres. The admin role owns the schema and runs migrations; the app role is a
    # non-superuser so row-level security actually applies to it (superusers bypass RLS).
    db_host: str = "localhost"
    db_port: int = 5433  # 5432 is often taken by a native Postgres install
    db_name: str = "chat9to5_rag"
    db_admin_user: str = "chat9to5_user"
    db_admin_password: SecretStr = SecretStr("")
    db_app_user: str = "chat9to5_app"
    db_app_password: SecretStr = SecretStr("")

    redis_url: str = "redis://localhost:6379/0"

    # Fixed when the chunks table is created; changing it later needs a migration.
    embedding_dim: int = Field(default=1024, ge=1, le=2000)

    def _dsn(self, driver: str, user: str, password: SecretStr) -> str:
        return (
            f"postgresql+{driver}://{user}:{password.get_secret_value()}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def app_dsn(self) -> str:
        return self._dsn("asyncpg", self.db_app_user, self.db_app_password)

    @property
    def admin_dsn_sync(self) -> str:
        return self._dsn("psycopg", self.db_admin_user, self.db_admin_password)


@lru_cache
def get_settings() -> Settings:
    return Settings()
