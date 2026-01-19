"""Tests for Watchdog component."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from panebus.config import Config
from panebus.redis_client import RedisClient
from panebus.watchdog import (
    PANE_ID_PATTERN,
    ROLE_PATTERN,
    TARGET_PATTERN,
    Watchdog,
)


class TestWatchdogInitialization:
    """Tests for Watchdog initialization."""

    def test_watchdog_init(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test Watchdog construction."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog.config is not None
        assert watchdog.redis is not None

    def test_watchdog_custom_config(
        self, test_config: Config, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test Watchdog with custom config."""
        watchdog = Watchdog(config=test_config)
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog.config == test_config


class TestWatchdogValidation:
    """Tests for input validation."""

    def test_validate_pane_id_valid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test pane_id validation with valid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_pane_id("%1") is True
        assert watchdog._validate_pane_id("%123") is True
        assert watchdog._validate_pane_id("%0") is True

    def test_validate_pane_id_invalid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test pane_id validation with invalid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_pane_id("1") is False
        assert watchdog._validate_pane_id("pane-1") is False
        assert watchdog._validate_pane_id("%abc") is False
        assert watchdog._validate_pane_id("%; rm -rf /") is False
        assert watchdog._validate_pane_id("") is False

    def test_validate_role_valid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test role validation with valid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_role("worker") is True
        assert watchdog._validate_role("worker-vision") is True
        assert watchdog._validate_role("Worker123") is True
        assert watchdog._validate_role("a") is True

    def test_validate_role_invalid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test role validation with invalid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_role("") is False
        assert watchdog._validate_role("123worker") is False
        assert watchdog._validate_role("worker; rm -rf /") is False
        assert watchdog._validate_role("-worker") is False
        assert watchdog._validate_role("a" * 100) is False  # Too long

    def test_validate_target_valid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test target validation with valid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_target("panebus:0.1") is True
        assert watchdog._validate_target("session:window.0") is True
        assert watchdog._validate_target("my-session:main") is True
        assert watchdog._validate_target("s1:w1.5") is True

    def test_validate_target_invalid(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test target validation with invalid input."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        assert watchdog._validate_target("") is False
        assert watchdog._validate_target("panebus") is False  # Missing colon
        assert watchdog._validate_target(":window") is False  # Empty session
        assert watchdog._validate_target("session:") is False  # Empty window
        assert watchdog._validate_target("session:window; rm -rf /") is False


class TestValidationPatterns:
    """Tests for validation regex patterns."""

    def test_pane_id_pattern(self) -> None:
        """Test PANE_ID_PATTERN regex."""
        assert PANE_ID_PATTERN.match("%0") is not None
        assert PANE_ID_PATTERN.match("%123") is not None
        assert PANE_ID_PATTERN.match("%9999") is not None

        assert PANE_ID_PATTERN.match("") is None
        assert PANE_ID_PATTERN.match("0") is None
        assert PANE_ID_PATTERN.match("%") is None
        assert PANE_ID_PATTERN.match("%a") is None

    def test_role_pattern(self) -> None:
        """Test ROLE_PATTERN regex."""
        assert ROLE_PATTERN.match("worker") is not None
        assert ROLE_PATTERN.match("Worker") is not None
        assert ROLE_PATTERN.match("worker-vision") is not None
        assert ROLE_PATTERN.match("worker_task") is not None
        assert ROLE_PATTERN.match("a123") is not None

        assert ROLE_PATTERN.match("") is None
        assert ROLE_PATTERN.match("123") is None
        assert ROLE_PATTERN.match("123worker") is None
        assert ROLE_PATTERN.match("-worker") is None

    def test_target_pattern(self) -> None:
        """Test TARGET_PATTERN regex."""
        assert TARGET_PATTERN.match("s:w") is not None
        assert TARGET_PATTERN.match("session:window") is not None
        assert TARGET_PATTERN.match("my-session:my-window") is not None
        assert TARGET_PATTERN.match("session:window.0") is not None
        assert TARGET_PATTERN.match("session:window.123") is not None

        assert TARGET_PATTERN.match("") is None
        assert TARGET_PATTERN.match("session") is None
        assert TARGET_PATTERN.match(":window") is None
        assert TARGET_PATTERN.match("session:") is None


class TestWatchdogHealthCheck:
    """Tests for health check functionality."""

    def test_check_health_healthy_pane(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test health check for healthy pane."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register and send heartbeat
        redis_client.register_pane("%1", "panebus:0.1", "worker")
        redis_client.heartbeat("%1")

        # Should not trigger respawn or quarantine
        watchdog._check_pane_health("%1")

        # Still active
        assert "%1" in redis_client.get_active_panes()

    def test_check_health_shutting_down_pane(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test health check for pane that's shutting down."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register and set shutting_down status
        redis_client.register_pane("%1", "panebus:0.1", "worker")
        redis_client.set_pane_status("%1", "shutting_down")

        # Should not trigger respawn
        watchdog._check_pane_health("%1")

        # Still active (shutting down gracefully)
        assert "%1" in redis_client.get_active_panes()


class TestWatchdogRespawn:
    """Tests for respawn functionality."""

    def test_respawn_invalid_pane_id(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test respawn rejects invalid pane_id."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Should not attempt subprocess call with invalid pane_id
        with patch("subprocess.run") as mock_run:
            watchdog._respawn("invalid-pane")
            mock_run.assert_not_called()

    def test_respawn_no_target(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test respawn handles missing target."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane without target
        redis_client.register_pane("%1", "", "worker")

        with patch("subprocess.run") as mock_run:
            watchdog._respawn("%1")
            mock_run.assert_not_called()

    def test_respawn_invalid_target(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test respawn rejects invalid target."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane with malicious target
        redis_client.register_pane("%1", "target; rm -rf /", "worker")

        with patch("subprocess.run") as mock_run:
            watchdog._respawn("%1")
            mock_run.assert_not_called()

    def test_respawn_invalid_role(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test respawn rejects invalid role."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane with malicious role
        redis_client.register_pane("%1", "panebus:0.1", "worker; rm -rf /")

        with patch("subprocess.run") as mock_run:
            watchdog._respawn("%1")
            mock_run.assert_not_called()

    def test_respawn_success(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test successful respawn."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane
        redis_client.register_pane("%1", "panebus:0.1", "worker")

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)

            watchdog._respawn("%1")

            mock_run.assert_called_once()
            args = mock_run.call_args[0][0]
            assert args[0] == "tmux"
            assert args[1] == "respawn-pane"
            assert "-t" in args
            assert "panebus:0.1" in args

        # Respawn should be recorded
        assert redis_client.get_respawn_count("%1") == 1


class TestWatchdogCrashLoop:
    """Tests for crash loop protection."""

    def test_crash_loop_detection(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test crash loop detection triggers quarantine."""
        watchdog = Watchdog(config=test_config)
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane
        redis_client.register_pane("%1", "panebus:0.1", "worker")

        # Record respawns to trigger crash loop (limit is 3 in test config)
        redis_client.record_respawn("%1")
        redis_client.record_respawn("%1")
        redis_client.record_respawn("%1")

        assert redis_client.is_crash_looping("%1") is True

    def test_quarantine_pane(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test quarantine moves pane to quarantine set."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane
        redis_client.register_pane("%1", "panebus:0.1", "worker")

        # Quarantine
        watchdog._quarantine("%1")

        # Should be quarantined
        assert "%1" in redis_client.get_quarantined_panes()
        assert "%1" not in redis_client.get_active_panes()


class TestWatchdogRecovery:
    """Tests for stale command recovery."""

    def test_recover_stale_commands(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test recovering stale commands."""
        watchdog = Watchdog(config=test_config)
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane (no heartbeat = dead worker)
        redis_client.register_pane("%1", "panebus:0.1", "worker")

        # Simulate command in processing list
        cmd_json = '{"id": "123", "type": "ping"}'
        redis_client.client.lpush("processing:%1", cmd_json)

        # Recover
        watchdog._recover_pane_commands("%1", test_config.timing.command_timeout)

        # Command should be back in queue
        assert redis_client.get_queue_depth("%1") == 1

    def test_no_recovery_for_live_worker(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test no recovery when worker is alive."""
        watchdog = Watchdog(config=test_config)
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register pane with heartbeat
        redis_client.register_pane("%1", "panebus:0.1", "worker")
        redis_client.heartbeat("%1")

        # Simulate command in processing list
        cmd_json = '{"id": "123", "type": "ping"}'
        redis_client.client.lpush("processing:%1", cmd_json)

        # Attempt recovery
        watchdog._recover_pane_commands("%1", test_config.timing.command_timeout)

        # Command should NOT be moved (worker is alive)
        assert redis_client.get_queue_depth("%1") == 0


class TestWatchdogUnquarantine:
    """Tests for unquarantine functionality."""

    def test_unquarantine_success(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test successful unquarantine."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        # Register and quarantine
        redis_client.register_pane("%1", "panebus:0.1", "worker")
        redis_client.quarantine_pane("%1")

        # Unquarantine with force
        result = watchdog.unquarantine("%1", force=True)

        assert result is True
        assert "%1" in redis_client.get_active_panes()
        assert "%1" not in redis_client.get_quarantined_panes()

    def test_unquarantine_not_quarantined(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test unquarantine fails for non-quarantined pane."""
        watchdog = Watchdog()
        monkeypatch.setattr(watchdog, "redis", redis_client)

        result = watchdog.unquarantine("%nonexistent", force=True)

        assert result is False
