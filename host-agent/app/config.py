"""Configuration for the LightningVM Firecracker Host Agent."""

import socket
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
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

    host_name: str = Field(default_factory=socket.gethostname)
    agent_identity: str = Field(default_factory=lambda: f"host-agent-{socket.gethostname()}")
    bind_host: str = "127.0.0.1"
    bind_port: int = 8090

    control_plane_url: str = "http://127.0.0.1:8000"
    shared_token: SecretStr = SecretStr("replace-with-local-dev-host-agent-token")
    enable_control_plane_sync: bool = True
    heartbeat_interval_seconds: float = Field(default=10.0, gt=0.5)

    firecracker_bin: Path = Path("/usr/local/bin/firecracker")
    images_dir: Path = Path("/var/lib/lightningvm/images")
    workspaces_dir: Path = Path("/var/lib/lightningvm/workspaces")

    guest_vsock_port: int = Field(default=5050, ge=1, le=65535)
    guest_ready_timeout_seconds: float = Field(default=15.0, gt=0.2)
    stop_grace_seconds: float = Field(default=2.0, gt=0.1)
    require_manifest_digest_match: bool = False

    allowed_profiles: dict[str, dict[str, int]] = Field(default_factory=_default_profiles)


@lru_cache
def get_agent_settings() -> HostAgentSettings:
    """Return cached Host Agent settings."""
    return HostAgentSettings()
