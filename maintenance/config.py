"""Controller settings, read from environment variables or the local .env file."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MaintenanceSettings(BaseSettings):
    """Everything the controller needs. The backend's own variables are ignored."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Render
    render_api_key: str = ""
    render_api_url: str = "https://api.render.com/v1"
    render_owner_id: str = ""
    render_service_id: str = ""
    render_postgres_id: str = ""  # first instance; after a swap the state file wins

    # The new database is created with these values, set explicitly.
    new_db_plan: str = "free"
    new_db_region: str = "frankfurt"
    new_db_version: str = "16"
    new_db_name_prefix: str = "tracker-db"
    new_db_ip_allow: str = "0.0.0.0/0"  # used only if the old allow list is unknown

    # Backend
    backend_url: str = ""
    admin_token: str = ""

    # Local machine
    backup_dir: Path = Path("backups")
    state_dir: Path = Path("maintenance/state")
    log_dir: Path = Path("maintenance/logs")
    pg_bin_dir: Path = Path("/opt/homebrew/opt/postgresql@16/bin")
    local_pg_url: str = "postgresql://localhost:5432/postgres"

    # Scheduler
    check_interval_min: int = 60
    planned_maintenance_at: datetime | None = None
    expiry_warn_days: int = 3

    # Timing (seconds)
    freeze_wait_seconds: int = 5
    poll_interval_seconds: int = 10
    create_timeout_seconds: int = 600
    delete_timeout_seconds: int = 300
    deploy_timeout_seconds: int = 1200

    log_level: str = "INFO"

    @field_validator("planned_maintenance_at", mode="before")
    @classmethod
    def empty_means_none(cls, value: object) -> object:
        return None if value in ("", None) else value

    @field_validator("planned_maintenance_at")
    @classmethod
    def as_utc(cls, value: datetime | None) -> datetime | None:
        """A time without a timezone is taken as UTC."""
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def missing(self, *names: str) -> list[str]:
        """Names of required settings that are empty."""
        return [name.upper() for name in names if not getattr(self, name)]
