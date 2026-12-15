"""Configuration for the LightningVM Firecracker Host Agent."""

import os
import socket
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_profiles() -> dict[str, dict[str, int]]:
    return {
        "small": {"vcpu": 1, "memory_mb": 256, "disk_mb": 512},
        "medium": {"vcpu": 2, "memory_mb": 512, "disk_mb": 1024},
    }


class HostAgentSettings(BaseSettings):
    """Typed Host Agent runtime settings."""

    model_config = SettingsConfigDict(
        env_prefix="LIGHTNINGVM_AGENT_",
        env_file=(".env", "/etc/lightningvm/host-agent.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Literal["development", "test", "production"] = "development"
    host_name: str = Field(default_factory=socket.gethostname)
    agent_identity: str = Field(default_factory=lambda: f"host-agent-{socket.gethostname()}")
    bind_host: str = "127.0.0.1"
    bind_port: int = 8090

    control_plane_url: str = "http://127.0.0.1:8000"
    shared_token: SecretStr = SecretStr("replace-with-local-dev-host-agent-token")
    control_plane_token: SecretStr | None = None
    hmac_secret: SecretStr = SecretStr("replace-with-local-dev-host-hmac-secret-32c")
    redis_url: str = "redis://127.0.0.1:6379/0"
    max_clock_skew_seconds: int = Field(default=60, ge=5, le=300)
    require_replay_protection: bool = True

    tls_ca_file: Path | None = None
    tls_cert_file: Path | None = None
    tls_key_file: Path | None = None
    require_mtls: bool = False
    allow_insecure_http_in_dev: bool = True

    enable_control_plane_sync: bool = True
    heartbeat_interval_seconds: float = Field(default=10.0, gt=0.5)
    credential_state_file: Path | None = None

    firecracker_bin: Path = Path("/usr/local/bin/firecracker")
    images_dir: Path = Path("/var/lib/lightningvm/images")
    workspaces_dir: Path = Path("/var/lib/lightningvm/workspaces")

    guest_vsock_port: int = Field(default=5050, ge=1, le=65535)
    guest_ready_timeout_seconds: float = Field(default=15.0, gt=0.2)
    stop_grace_seconds: float = Field(default=2.0, gt=0.1)
    require_manifest_digest_match: bool = False

    allowed_profiles: dict[str, dict[str, int]] = Field(default_factory=_default_profiles)

    @model_validator(mode="after")
    def validate_tls_and_production_settings(self) -> "HostAgentSettings":
        """Verify configured TLS files and fail closed on insecure production settings."""
        for env_name, file_path in (
            ("LIGHTNINGVM_AGENT_TLS_CA_FILE", self.tls_ca_file),
            ("LIGHTNINGVM_AGENT_TLS_CERT_FILE", self.tls_cert_file),
            ("LIGHTNINGVM_AGENT_TLS_KEY_FILE", self.tls_key_file),
        ):
            if file_path is not None:
                if not file_path.is_file() or not os.access(file_path, os.R_OK):
                    raise ValueError(f"{env_name} must point to an existing readable file")

        if (self.tls_cert_file is None) != (self.tls_key_file is None):
            raise ValueError(
                "LIGHTNINGVM_AGENT_TLS_CERT_FILE and LIGHTNINGVM_AGENT_TLS_KEY_FILE "
                "must both be configured together"
            )

        if self.require_mtls and self.tls_ca_file is None:
            raise ValueError("LIGHTNINGVM_AGENT_TLS_CA_FILE is required when mTLS is enabled")

        if self.environment in ("development", "test") and not self.allow_insecure_http_in_dev:
            if not self.control_plane_url.lower().startswith("https://"):
                raise ValueError(
                    "LIGHTNINGVM_AGENT_CONTROL_PLANE_URL must use https:// when "
                    "ALLOW_INSECURE_HTTP_IN_DEV=false"
                )

        if self.environment == "production":
            disallowed = ("replace-with-local-dev", "change-me", "placeholder", "ci-test")

            def _is_weak(secret_val: str, min_len: int) -> bool:
                lowered = secret_val.lower()
                return len(secret_val) < min_len or any(tok in lowered for tok in disallowed)

            if _is_weak(self.shared_token.get_secret_value(), 16):
                raise ValueError(
                    "LIGHTNINGVM_AGENT_SHARED_TOKEN must be a non-default secret in production"
                )
            if _is_weak(self.hmac_secret.get_secret_value(), 32):
                raise ValueError(
                    "LIGHTNINGVM_AGENT_HMAC_SECRET must be a non-default >=32 char secret"
                )
            if self.hmac_secret.get_secret_value() == self.shared_token.get_secret_value():
                raise ValueError(
                    "LIGHTNINGVM_AGENT_HMAC_SECRET must be separate from bearer credentials"
                )
            if not self.control_plane_url.lower().startswith("https://"):
                raise ValueError("LIGHTNINGVM_AGENT_CONTROL_PLANE_URL must use https://")
            if self.tls_ca_file is None or self.tls_cert_file is None or self.tls_key_file is None:
                raise ValueError("TLS CA, certificate, and key files are required in production")
            if not self.require_mtls:
                raise ValueError("LIGHTNINGVM_AGENT_REQUIRE_MTLS must be true in production")
            if not self.require_replay_protection or not self.redis_url:
                raise ValueError("Redis replay protection must remain enabled in production")
        return self


@lru_cache
def get_agent_settings() -> HostAgentSettings:
    """Return cached Host Agent settings."""
    return HostAgentSettings()
