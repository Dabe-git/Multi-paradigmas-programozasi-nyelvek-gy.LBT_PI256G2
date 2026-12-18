"""Application settings, read from environment variables or a local .env file."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Backend settings. Unknown variables (e.g. the controller's) are ignored."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./local.db"
    admin_token: str = ""
    maintenance_mode: bool = False
    log_level: str = "INFO"
    retry_after_seconds: int = 120

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, url: str) -> str:
        return sqlalchemy_url(url)


def sqlalchemy_url(url: str) -> str:
    """Render gives ``postgres://`` or ``postgresql://`` URLs; use psycopg 3 for them."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


@lru_cache
def get_settings() -> Settings:
    """Settings of the running app, read once."""
    return Settings()
