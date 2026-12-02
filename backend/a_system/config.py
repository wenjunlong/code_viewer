from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="A_SYSTEM_",
        case_sensitive=False,
        extra="ignore",
    )

    environment: Literal["development", "testing", "production"] = "development"
    database_url: str = "sqlite:///./a_system.sqlite3"
    database_url_file: Path | None = None
    artifact_root: Path = Path("./artifacts")
    frontend_root: Path | None = None
    allowed_repository_roots: list[Path] = Field(default_factory=lambda: [Path.cwd()])
    allowed_database_networks: list[str] = Field(default_factory=lambda: ["127.0.0.0/8", "::1/128"])
    auth_mode: Literal["dev", "oidc"] = "dev"
    dev_user_name: str = "Local Admin"
    auto_create_schema: bool = True
    max_active_jobs: int = Field(default=2, ge=1, le=16)
    worker_poll_seconds: float = Field(default=1.0, ge=0.1, le=60)
    worker_lease_seconds: int = Field(default=60, ge=30, le=3600)
    evidence_max_bytes: int = Field(default=200_000, ge=1_000, le=2_000_000)
    model_base_url: str | None = None
    model_api_key_file: Path | None = None
    model_name: str | None = None
    model_timeout_seconds: int = Field(default=120, ge=10, le=600)
    model_max_tasks: int = Field(default=50, ge=1, le=1000)
    model_max_input_tokens: int = Field(default=1_000_000, ge=1_000, le=100_000_000)
    investigation_max_steps: int = Field(default=8, ge=1, le=12)
    investigation_max_input_tokens: int = Field(default=120_000, ge=1_000, le=1_000_000)
    investigation_max_output_tokens: int = Field(default=12_000, ge=100, le=100_000)
    investigation_max_seconds: int = Field(default=180, ge=10, le=600)
    investigation_observation_bytes: int = Field(default=65_536, ge=1_000, le=200_000)
    investigation_total_observation_bytes: int = Field(default=262_144, ge=10_000, le=2_000_000)
    investigation_max_claims: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_production_safety(self) -> Settings:
        if self.database_url_file is not None:
            try:
                value = self.database_url_file.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise ValueError("DATABASE_URL_FILE cannot be read") from exc
            if not value:
                raise ValueError("DATABASE_URL_FILE is empty")
            self.database_url = value
        if self.environment == "production":
            if not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
                raise ValueError("production requires PostgreSQL")
            if self.auth_mode == "dev":
                raise ValueError("AUTH_MODE=dev is forbidden in production")
            if self.auto_create_schema:
                raise ValueError("AUTO_CREATE_SCHEMA must be false in production")
        return self

    def prepare_directories(self) -> None:
        self.artifact_root.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.prepare_directories()
    return settings
