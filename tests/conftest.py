"""Pytest fixtures for PaneBus tests."""

from __future__ import annotations

from collections.abc import Generator

import fakeredis
import pytest

from panebus.config import Config, CrashLoopConfig, RedisConfig, TimingConfig
from panebus.redis_client import RedisClient, reset_pool


@pytest.fixture
def fake_redis() -> Generator[fakeredis.FakeRedis, None, None]:
    """Provide a fake Redis instance for testing."""
    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server, decode_responses=True)
    yield client
    client.flushall()


@pytest.fixture
def test_config() -> Config:
    """Provide a test configuration with fast timings."""
    return Config(
        redis=RedisConfig(
            url="redis://localhost:6379/15",  # Use test database
            max_connections=5,
            socket_timeout=1.0,
            socket_connect_timeout=1.0,
        ),
        timing=TimingConfig(
            heartbeat_interval=1,
            heartbeat_ttl=5,
            command_timeout=10,
            recovery_interval=5,
            blmove_timeout=0.5,
        ),
        crash_loop=CrashLoopConfig(
            respawn_limit=3,
            respawn_window=60,
        ),
        log_level="DEBUG",
        max_queue_depth=10,
    )


@pytest.fixture
def redis_client(
    fake_redis: fakeredis.FakeRedis, test_config: Config, monkeypatch: pytest.MonkeyPatch
) -> Generator[RedisClient, None, None]:
    """Provide a RedisClient backed by fake Redis."""
    # Reset global pool
    reset_pool()

    # Patch get_redis to return our fake
    def mock_get_redis(config=None):
        return fake_redis

    monkeypatch.setattr("panebus.redis_client.get_redis", mock_get_redis)

    client = RedisClient(test_config)
    client._client = fake_redis

    yield client

    reset_pool()
