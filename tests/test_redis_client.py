"""Tests for Redis client wrapper."""

from __future__ import annotations

import fakeredis

from panebus.config import Config
from panebus.redis_client import RedisClient


class TestPaneRegistration:
    """Tests for pane registration operations."""

    def test_register_pane(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test registering a pane."""
        redis_client.register_pane("%12", "panebus:0.2", "worker-vision")

        # Check metadata
        meta = fake_redis.hgetall("panes:meta:%12")
        assert meta["target"] == "panebus:0.2"
        assert meta["role"] == "worker-vision"
        assert meta["status"] == "running"
        assert "started_at" in meta

        # Check active set
        assert fake_redis.sismember("panes:active", "%12")

    def test_deregister_pane(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test deregistering a pane."""
        # First register
        redis_client.register_pane("%12", "panebus:0.2", "worker")
        redis_client.heartbeat("%12")

        # Then deregister
        redis_client.deregister_pane("%12")

        assert not fake_redis.sismember("panes:active", "%12")
        assert not fake_redis.exists("hb:%12")

    def test_get_active_panes(self, redis_client: RedisClient) -> None:
        """Test listing active panes."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")
        redis_client.register_pane("%3", "panebus:0.2", "worker")

        active = redis_client.get_active_panes()
        assert len(active) == 3
        assert "%1" in active
        assert "%2" in active
        assert "%3" in active

    def test_get_pane_meta(self, redis_client: RedisClient) -> None:
        """Test getting pane metadata."""
        redis_client.register_pane("%5", "panebus:1.0", "processor")

        meta = redis_client.get_pane_meta("%5")
        assert meta["role"] == "processor"
        assert meta["target"] == "panebus:1.0"

    def test_set_pane_status(self, redis_client: RedisClient) -> None:
        """Test setting pane status."""
        redis_client.register_pane("%5", "panebus:0.0", "worker")

        redis_client.set_pane_status("%5", "shutting_down")

        meta = redis_client.get_pane_meta("%5")
        assert meta["status"] == "shutting_down"


class TestHeartbeat:
    """Tests for heartbeat operations."""

    def test_heartbeat(self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis) -> None:
        """Test sending a heartbeat."""
        redis_client.heartbeat("%12")

        assert fake_redis.exists("hb:%12")
        ttl = fake_redis.ttl("hb:%12")
        assert 1 <= ttl <= 60  # Should be set with TTL

    def test_check_heartbeat_exists(self, redis_client: RedisClient) -> None:
        """Test checking heartbeat when it exists."""
        redis_client.heartbeat("%12")
        assert redis_client.check_heartbeat("%12") is True

    def test_check_heartbeat_missing(self, redis_client: RedisClient) -> None:
        """Test checking heartbeat when missing."""
        assert redis_client.check_heartbeat("%nonexistent") is False


class TestCommandQueue:
    """Tests for command queue operations."""

    def test_push_command(self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis) -> None:
        """Test pushing a command to queue."""
        redis_client.push_command("%12", '{"id": "123", "type": "ping"}')

        # Check queue
        depth = fake_redis.llen("cmd:%12")
        assert depth == 1

    def test_queue_depth(self, redis_client: RedisClient) -> None:
        """Test getting queue depth."""
        redis_client.push_command("%12", '{"id": "1", "type": "ping"}')
        redis_client.push_command("%12", '{"id": "2", "type": "ping"}')
        redis_client.push_command("%12", '{"id": "3", "type": "ping"}')

        depth = redis_client.get_queue_depth("%12")
        assert depth == 3

    def test_ack_command(self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis) -> None:
        """Test acknowledging a command."""
        cmd_json = '{"id": "123", "type": "ping"}'

        # Simulate BLMOVE by directly adding to processing
        fake_redis.lpush("processing:%12", cmd_json)

        # Acknowledge
        redis_client.ack_command("%12", cmd_json)

        # Should be removed from processing
        processing = fake_redis.lrange("processing:%12", 0, -1)
        assert cmd_json not in processing


class TestIdempotency:
    """Tests for idempotency operations."""

    def test_mark_executed(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test marking a command as executed."""
        redis_client.mark_executed("cmd-123")

        assert fake_redis.exists("executed:cmd-123")

    def test_is_executed(self, redis_client: RedisClient) -> None:
        """Test checking if command was executed."""
        assert redis_client.is_executed("cmd-123") is False

        redis_client.mark_executed("cmd-123")
        assert redis_client.is_executed("cmd-123") is True


class TestDeadLetterQueue:
    """Tests for DLQ operations."""

    def test_push_dlq(self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis) -> None:
        """Test pushing to DLQ."""
        entry = '{"error": "timeout"}'
        redis_client.push_dlq(entry)

        assert fake_redis.llen("dlq") == 1

    def test_get_dlq(self, redis_client: RedisClient) -> None:
        """Test getting DLQ entries."""
        redis_client.push_dlq('{"error": "timeout"}')
        redis_client.push_dlq('{"error": "connection"}')

        entries = redis_client.get_dlq(10)
        assert len(entries) == 2

    def test_dlq_length(self, redis_client: RedisClient) -> None:
        """Test getting DLQ length."""
        redis_client.push_dlq('{"error": "1"}')
        redis_client.push_dlq('{"error": "2"}')
        redis_client.push_dlq('{"error": "3"}')

        assert redis_client.dlq_length() == 3


class TestCrashLoopProtection:
    """Tests for crash loop protection."""

    def test_record_respawn(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test recording a respawn."""
        redis_client.record_respawn("%12")

        count = fake_redis.zcard("respawns:%12")
        assert count == 1

    def test_get_respawn_count(self, redis_client: RedisClient) -> None:
        """Test getting respawn count."""
        redis_client.record_respawn("%12")
        redis_client.record_respawn("%12")
        redis_client.record_respawn("%12")

        count = redis_client.get_respawn_count("%12")
        assert count == 3

    def test_is_crash_looping(self, redis_client: RedisClient, test_config: Config) -> None:
        """Test crash loop detection."""
        # Below limit
        redis_client.record_respawn("%12")
        redis_client.record_respawn("%12")
        assert redis_client.is_crash_looping("%12") is False

        # At limit (3 in test config)
        redis_client.record_respawn("%12")
        assert redis_client.is_crash_looping("%12") is True


class TestQuarantine:
    """Tests for quarantine operations."""

    def test_quarantine_pane(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test quarantining a pane."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")

        redis_client.quarantine_pane("%12")

        assert not fake_redis.sismember("panes:active", "%12")
        assert fake_redis.sismember("panes:quarantined", "%12")
        meta = redis_client.get_pane_meta("%12")
        assert meta["status"] == "quarantined"

    def test_unquarantine_pane(
        self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis
    ) -> None:
        """Test unquarantining a pane."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")
        redis_client.quarantine_pane("%12")

        redis_client.unquarantine_pane("%12")

        assert fake_redis.sismember("panes:active", "%12")
        assert not fake_redis.sismember("panes:quarantined", "%12")
        meta = redis_client.get_pane_meta("%12")
        assert meta["status"] == "running"

    def test_get_quarantined_panes(self, redis_client: RedisClient) -> None:
        """Test listing quarantined panes."""
        redis_client.register_pane("%1", "panebus:0.0", "worker")
        redis_client.register_pane("%2", "panebus:0.1", "worker")

        redis_client.quarantine_pane("%1")
        redis_client.quarantine_pane("%2")

        quarantined = redis_client.get_quarantined_panes()
        assert "%1" in quarantined
        assert "%2" in quarantined


class TestEvents:
    """Tests for event stream operations."""

    def test_emit_event(self, redis_client: RedisClient, fake_redis: fakeredis.FakeRedis) -> None:
        """Test emitting an event."""
        redis_client.emit_event("worker_started", "%12", {"role": "worker"})

        # Check stream has entry
        events = fake_redis.xrange("events", "-", "+")
        assert len(events) == 1

        _, data = events[0]
        assert data["pane_id"] == "%12"
        assert data["event"] == "worker_started"

    def test_get_events(self, redis_client: RedisClient) -> None:
        """Test getting events."""
        redis_client.emit_event("worker_started", "%1")
        redis_client.emit_event("worker_started", "%2")
        redis_client.emit_event("command_received", "%1")

        events = redis_client.get_events(count=10)
        assert len(events) == 3
