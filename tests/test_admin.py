"""Tests for Admin component."""

from __future__ import annotations

import pytest

from panebus.admin import Admin, PaneNotFoundError, QueueFullError
from panebus.redis_client import RedisClient
from panebus.schema import Command


class TestAdminDiscovery:
    """Tests for Admin discovery operations."""

    def test_list_panes(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test listing active panes."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        panes = admin.list_panes()
        assert len(panes) == 2
        assert any(p.pane_id == "%1" for p in panes)
        assert any(p.pane_id == "%2" for p in panes)

    def test_find_panes_by_role(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test finding panes by role."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")
        redis_client.register_pane("%3", "panebus:0.2", "worker")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        workers = admin.find_panes_by_role("worker")
        assert len(workers) == 2
        assert all(p.role == "worker" for p in workers)

    def test_get_pane(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test getting a specific pane."""
        redis_client.register_pane("%12", "panebus:0.2", "processor")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        pane = admin.get_pane("%12")
        assert pane is not None
        assert pane.pane_id == "%12"
        assert pane.role == "processor"

    def test_get_pane_not_found(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting a non-existent pane."""
        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        pane = admin.get_pane("%nonexistent")
        assert pane is None


class TestAdminDispatch:
    """Tests for Admin dispatch operations."""

    def test_dispatch(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test dispatching a command."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        cmd = Command(type="ping")
        admin.dispatch("%12", cmd)

        depth = redis_client.get_queue_depth("%12")
        assert depth == 1

    def test_dispatch_pane_not_found(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatch to non-existent pane raises error."""
        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        cmd = Command(type="ping")
        with pytest.raises(PaneNotFoundError):
            admin.dispatch("%nonexistent", cmd)

    def test_dispatch_queue_full(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatch when queue is full raises error."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")

        # Fill queue to limit (10 in test config)
        for i in range(test_config.max_queue_depth):
            redis_client.push_command("%12", f'{{"id": "{i}", "type": "ping"}}')

        admin = Admin(test_config)
        monkeypatch.setattr(admin, "redis", redis_client)

        cmd = Command(type="ping")
        with pytest.raises(QueueFullError):
            admin.dispatch("%12", cmd)

    def test_dispatch_by_role(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatching to all panes with a role."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")
        redis_client.register_pane("%3", "panebus:0.2", "worker")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        cmd = Command(type="ping")
        dispatched = admin.dispatch_by_role("worker", cmd)

        assert len(dispatched) == 2
        assert "%2" in dispatched
        assert "%3" in dispatched
        assert "%1" not in dispatched

    def test_broadcast(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test broadcasting to all panes."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")
        redis_client.register_pane("%3", "panebus:0.2", "worker")

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        cmd = Command(type="ping")
        dispatched = admin.broadcast(cmd)

        assert len(dispatched) == 3


class TestAdminStatus:
    """Tests for Admin status operations."""

    def test_get_queue_depth(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting queue depth."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")
        redis_client.push_command("%12", '{"id": "1", "type": "ping"}')
        redis_client.push_command("%12", '{"id": "2", "type": "ping"}')

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        depth = admin.get_queue_depth("%12")
        assert depth == 2

    def test_check_health(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test health check."""
        redis_client.register_pane("%12", "panebus:0.2", "worker")
        redis_client.heartbeat("%12")
        redis_client.push_command("%12", '{"id": "1", "type": "ping"}')

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        health = admin.check_health("%12")
        assert health["pane_id"] == "%12"
        assert health["heartbeat_ok"] is True
        assert health["queue_depth"] == 1

    def test_get_system_status(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test system status."""
        redis_client.register_pane("%1", "panebus:0.0", "admin")
        redis_client.register_pane("%2", "panebus:0.1", "worker")
        redis_client.quarantine_pane("%2")
        redis_client.push_dlq('{"error": "test"}')

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        status = admin.get_system_status()
        assert status["active_panes"] == 1
        assert status["quarantined_panes"] == 1
        assert status["dlq_size"] == 1


class TestAdminDLQ:
    """Tests for Admin DLQ operations."""

    def test_list_dlq(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test listing DLQ entries."""
        cmd = Command(type="ping")
        entry = {
            "original_command": cmd.model_dump(),
            "error": "Timeout",
            "error_type": "timeout",
            "pane_id": "%12",
            "failed_at": 1705660800.0,
            "retry_count": 0,
            "permanent": False,
        }
        import json

        redis_client.push_dlq(json.dumps(entry))

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        entries = admin.list_dlq(10)
        assert len(entries) == 1
        assert entries[0].error_type == "timeout"

    def test_purge_dlq(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test purging DLQ."""
        redis_client.push_dlq('{"error": "1"}')
        redis_client.push_dlq('{"error": "2"}')

        admin = Admin()
        monkeypatch.setattr(admin, "redis", redis_client)

        count = admin.purge_dlq()
        assert count == 2
        assert redis_client.dlq_length() == 0
