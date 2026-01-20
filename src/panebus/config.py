"""Configuration management for PaneBus."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RedisConfig:
    """Redis connection configuration."""

    url: str = field(
        default_factory=lambda: os.getenv("PANEBUS_REDIS_URL", "redis://localhost:6379/0")
    )
    password: str | None = field(default_factory=lambda: os.getenv("PANEBUS_REDIS_PASSWORD"))
    max_connections: int = 10
    socket_timeout: float = 30.0  # Must be > blmove_timeout
    socket_connect_timeout: float = 2.0
    retry_on_timeout: bool = True
    health_check_interval: int = 30


@dataclass(frozen=True)
class TimingConfig:
    """Timing configuration for heartbeats and recovery."""

    heartbeat_interval: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_HEARTBEAT_INTERVAL", "10"))
    )
    heartbeat_ttl: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_HEARTBEAT_TTL", "60"))
    )
    command_timeout: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_COMMAND_TIMEOUT", "300"))
    )
    recovery_interval: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_RECOVERY_INTERVAL", "30"))
    )
    blmove_timeout: float = 5.0  # Seconds to block on BLMOVE


@dataclass(frozen=True)
class CrashLoopConfig:
    """Crash loop protection configuration."""

    respawn_limit: int = field(default_factory=lambda: int(os.getenv("PANEBUS_RESPAWN_LIMIT", "5")))
    respawn_window: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_RESPAWN_WINDOW", "300"))
    )


@dataclass(frozen=True)
class Config:
    """Main PaneBus configuration."""

    redis: RedisConfig = field(default_factory=RedisConfig)
    timing: TimingConfig = field(default_factory=TimingConfig)
    crash_loop: CrashLoopConfig = field(default_factory=CrashLoopConfig)
    log_level: str = field(default_factory=lambda: os.getenv("PANEBUS_LOG_LEVEL", "INFO"))
    session_name: str = field(default_factory=lambda: os.getenv("PANEBUS_SESSION", "panebus"))
    executed_ttl: int = field(
        default_factory=lambda: int(os.getenv("PANEBUS_EXECUTED_TTL", "3600"))
    )
    max_queue_depth: int = 100


def get_config() -> Config:
    """Get the current configuration."""
    return Config()
