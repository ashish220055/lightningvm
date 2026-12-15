"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Typed runtime configuration for the LightningVM Control Plane."""

    model_config = SettingsConfigDict(
        env_file=(".env", str(_ROOT_ENV_FILE)),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "LightningVM"
    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )

    # PostgreSQL
    database_url: str = (
        "postgresql+asyncpg://lightningvm:change-me-local-dev-only@localhost:5432/lightningvm"
    )
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_echo: bool = False

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    readiness_check_timeout_seconds: float = Field(default=2.0, gt=0.1, le=30.0)

    # Authentication & API Keys (used starting Milestone 2)
    jwt_secret_key: SecretStr = SecretStr("replace-with-local-dev-jwt-secret-min-32-chars")
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=15, ge=1)
    jwt_refresh_token_expire_days: int = Field(default=7, ge=1)
    api_key_pepper: SecretStr = SecretStr("replace-with-local-dev-api-key-pepper")
    auth_rate_limit_per_minute: int = Field(default=20, ge=1)
    api_rate_limit_per_minute: int = Field(default=120, ge=1)

    # Compute runtime & Host Agent
    vm_runtime: Literal["mock", "firecracker"] = "mock"
    host_agent_url: str = "http://localhost:8090"
    host_agent_shared_token: SecretStr = SecretStr("replace-with-local-dev-host-agent-token")
    host_heartbeat_timeout_seconds: int = Field(default=30, ge=5)
    enable_background_workers: bool = True
    expiry_worker_interval_seconds: float = Field(default=15.0, gt=0.1)
    reconciler_worker_interval_seconds: float = Field(default=30.0, gt=0.1)
    provisioning_timeout_seconds: int = Field(default=120, ge=5)

    # Prewarmed VM pool
    enable_prewarmed_pool: bool = False
    prewarmed_pool_size: int = Field(default=0, ge=0, le=50)
    prewarmed_pool_profile: str = "small"
    prewarmed_pool_image: str = "python-slim-v1"
    prewarmed_pool_interval_seconds: float = Field(default=10.0, gt=0.1)

    # Quotas & Execution guardrails
    default_user_max_concurrent_vms: int = Field(default=2, ge=1)
    min_vm_ttl_seconds: int = Field(default=30, ge=10)
    default_vm_ttl_seconds: int = Field(default=600, ge=30)
    max_vm_ttl_seconds: int = Field(default=3600, ge=60)
    max_execution_command_bytes: int = Field(default=16384, ge=64)
    max_execution_output_bytes: int = Field(default=65536, ge=256)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        if isinstance(value, list):
            return [str(origin).strip() for origin in value if str(origin).strip()]
        return ["http://localhost:5173"]

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """Reject placeholder development or CI secrets when running in production."""
        if self.environment == "production":
            disallowed = ("replace-with-local-dev", "change-me", "placeholder", "ci-test")

            def _is_weak(secret_val: str, min_len: int) -> bool:
                lowered = secret_val.lower()
                return len(secret_val) < min_len or any(tok in lowered for tok in disallowed)

            if _is_weak(self.jwt_secret_key.get_secret_value(), 32):
                raise ValueError(
                    "JWT_SECRET_KEY must be a non-default >=32 char secret in production"
                )
            if _is_weak(self.api_key_pepper.get_secret_value(), 16):
                raise ValueError("API_KEY_PEPPER must be a non-default secret in production")
            if _is_weak(self.host_agent_shared_token.get_secret_value(), 16):
                raise ValueError(
                    "HOST_AGENT_SHARED_TOKEN must be a non-default secret in production"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
