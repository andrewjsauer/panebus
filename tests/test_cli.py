"""Tests for CLI commands."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from panebus.cli import main
from panebus.redis_client import RedisClient


@pytest.fixture
def cli_runner() -> CliRunner:
    """Provide a Click CLI test runner."""
    return CliRunner()


class TestCliMain:
    """Tests for main CLI group."""

    def test_version(self, cli_runner: CliRunner) -> None:
        """Test --version flag."""
        result = cli_runner.invoke(main, ["--version"])

        assert result.exit_code == 0
        assert "0.1.0" in result.output

    def test_help(self, cli_runner: CliRunner) -> None:
        """Test --help flag."""
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "PaneBus" in result.output
        assert "worker" in result.output
        assert "watchdog" in result.output


class TestCliStatus:
    """Tests for status command."""

    def test_status_empty(
        self, cli_runner: CliRunner, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test status with no panes."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.get_system_status.return_value = {
                "active_panes": 0,
                "quarantined_panes": 0,
                "dlq_size": 0,
                "panes": [],
            }
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["status"])

            assert result.exit_code == 0
            assert "Active panes:     0" in result.output

    def test_status_with_panes(self, cli_runner: CliRunner) -> None:
        """Test status with active panes."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.get_system_status.return_value = {
                "active_panes": 2,
                "quarantined_panes": 0,
                "dlq_size": 1,
                "panes": [
                    {"pane_id": "%1", "role": "worker", "queue_depth": 5},
                    {"pane_id": "%2", "role": "processor", "queue_depth": 0},
                ],
            }
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["status"])

            assert result.exit_code == 0
            assert "Active panes:     2" in result.output
            assert "%1" in result.output
            assert "worker" in result.output


class TestCliPanes:
    """Tests for panes command."""

    def test_panes_empty(self, cli_runner: CliRunner) -> None:
        """Test panes with no active panes."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.list_panes.return_value = []
            mock_admin.list_quarantined.return_value = []
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["panes"])

            assert result.exit_code == 0
            assert "Active Panes:" in result.output

    def test_panes_with_data(self, cli_runner: CliRunner) -> None:
        """Test panes with active and quarantined panes."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()

            # Create mock PaneMeta objects
            mock_pane1 = MagicMock()
            mock_pane1.pane_id = "%1"
            mock_pane1.role = "worker"
            mock_pane1.status = "running"

            mock_pane2 = MagicMock()
            mock_pane2.pane_id = "%2"
            mock_pane2.role = "processor"
            mock_pane2.status = "quarantined"

            mock_admin.list_panes.return_value = [mock_pane1]
            mock_admin.list_quarantined.return_value = [mock_pane2]
            mock_admin.redis.check_heartbeat.return_value = True
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["panes"])

            assert result.exit_code == 0
            assert "%1" in result.output
            assert "Quarantined Panes:" in result.output


class TestCliDispatch:
    """Tests for dispatch command."""

    def test_dispatch_success(self, cli_runner: CliRunner) -> None:
        """Test successful command dispatch."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["dispatch", "%1", "ping"])

            assert result.exit_code == 0
            assert "Dispatched ping to %1" in result.output
            mock_admin.dispatch.assert_called_once()

    def test_dispatch_with_payload(self, cli_runner: CliRunner) -> None:
        """Test dispatch with JSON payload."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(
                main,
                ["dispatch", "%1", "prompt", "-p", '{"text": "Hello"}'],
            )

            assert result.exit_code == 0
            mock_admin.dispatch.assert_called_once()

    def test_dispatch_invalid_json(self, cli_runner: CliRunner) -> None:
        """Test dispatch with invalid JSON payload."""
        result = cli_runner.invoke(
            main,
            ["dispatch", "%1", "prompt", "-p", "not-json"],
        )

        assert result.exit_code == 1
        assert "Invalid JSON" in result.output

    def test_dispatch_failure(self, cli_runner: CliRunner) -> None:
        """Test dispatch failure handling."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.dispatch.side_effect = Exception("Pane not found")
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["dispatch", "%1", "ping"])

            assert result.exit_code == 1
            assert "Dispatch failed" in result.output


class TestCliBroadcast:
    """Tests for broadcast command."""

    def test_broadcast_success(self, cli_runner: CliRunner) -> None:
        """Test successful broadcast."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.broadcast.return_value = ["%1", "%2", "%3"]
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["broadcast", "ping"])

            assert result.exit_code == 0
            assert "Broadcast to 3 panes" in result.output

    def test_broadcast_invalid_json(self, cli_runner: CliRunner) -> None:
        """Test broadcast with invalid JSON payload."""
        result = cli_runner.invoke(
            main,
            ["broadcast", "prompt", "-p", "{invalid}"],
        )

        assert result.exit_code == 1
        assert "Invalid JSON" in result.output


class TestCliDispatchRole:
    """Tests for dispatch-role command."""

    def test_dispatch_role_success(self, cli_runner: CliRunner) -> None:
        """Test successful dispatch by role."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.dispatch_by_role.return_value = ["%1", "%2"]
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["dispatch-role", "worker", "ping"])

            assert result.exit_code == 0
            assert "Dispatched to 2 panes" in result.output


class TestCliDLQ:
    """Tests for DLQ commands."""

    def test_dlq_empty(self, cli_runner: CliRunner) -> None:
        """Test DLQ when empty."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.list_dlq.return_value = []
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["dlq"])

            assert result.exit_code == 0
            assert "DLQ is empty" in result.output

    def test_dlq_with_entries(self, cli_runner: CliRunner) -> None:
        """Test DLQ with entries."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()

            # Create mock DLQ entry
            mock_cmd = MagicMock()
            mock_cmd.id = "test-id-12345678"
            mock_cmd.type = "prompt"

            mock_entry = MagicMock()
            mock_entry.original_command = mock_cmd
            mock_entry.pane_id = "%1"
            mock_entry.error_type = "timeout"

            mock_admin.list_dlq.return_value = [mock_entry]
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["dlq"])

            assert result.exit_code == 0
            assert "Dead Letter Queue" in result.output
            assert "test-id" in result.output


class TestCliEvents:
    """Tests for events command."""

    def test_events_empty(self, cli_runner: CliRunner) -> None:
        """Test events when empty."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.get_recent_events.return_value = []
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["events"])

            assert result.exit_code == 0
            assert "No events" in result.output

    def test_events_with_data(self, cli_runner: CliRunner) -> None:
        """Test events with data."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.get_recent_events.return_value = [
                {
                    "timestamp": "2024-01-15T10:00:00",
                    "event": "worker_started",
                    "pane_id": "%1",
                },
            ]
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["events"])

            assert result.exit_code == 0
            assert "Recent Events" in result.output
            assert "worker_started" in result.output


class TestCliConfig:
    """Tests for config command."""

    def test_config(self, cli_runner: CliRunner) -> None:
        """Test config display."""
        with patch("panebus.cli.get_config") as mock_get_config:
            mock_config = MagicMock()
            mock_config.redis.url = "redis://localhost:6379/0"
            mock_config.timing.heartbeat_interval = 10
            mock_config.timing.heartbeat_ttl = 60
            mock_config.timing.command_timeout = 300
            mock_config.timing.recovery_interval = 30
            mock_config.crash_loop.respawn_limit = 5
            mock_config.crash_loop.respawn_window = 300
            mock_config.max_queue_depth = 100
            mock_config.log_level = "INFO"
            mock_get_config.return_value = mock_config

            result = cli_runner.invoke(main, ["config"])

            assert result.exit_code == 0
            assert "PaneBus Configuration" in result.output
            assert "Heartbeat interval" in result.output


class TestCliUnquarantine:
    """Tests for unquarantine command."""

    def test_unquarantine_success(self, cli_runner: CliRunner) -> None:
        """Test successful unquarantine."""
        with patch("panebus.watchdog.Watchdog") as MockWatchdog:
            mock_watchdog = MagicMock()
            mock_watchdog.unquarantine.return_value = True
            MockWatchdog.return_value = mock_watchdog

            result = cli_runner.invoke(main, ["unquarantine", "%1"])

            assert result.exit_code == 0
            assert "Unquarantined %1" in result.output

    def test_unquarantine_failure(self, cli_runner: CliRunner) -> None:
        """Test unquarantine failure."""
        with patch("panebus.watchdog.Watchdog") as MockWatchdog:
            mock_watchdog = MagicMock()
            mock_watchdog.unquarantine.return_value = False
            MockWatchdog.return_value = mock_watchdog

            result = cli_runner.invoke(main, ["unquarantine", "%1"])

            assert result.exit_code == 1
            assert "Failed to unquarantine" in result.output

    def test_unquarantine_force(self, cli_runner: CliRunner) -> None:
        """Test unquarantine with force flag."""
        with patch("panebus.watchdog.Watchdog") as MockWatchdog:
            mock_watchdog = MagicMock()
            mock_watchdog.unquarantine.return_value = True
            MockWatchdog.return_value = mock_watchdog

            result = cli_runner.invoke(main, ["unquarantine", "%1", "--force"])

            assert result.exit_code == 0
            mock_watchdog.unquarantine.assert_called_once_with("%1", force=True)


class TestCliReplay:
    """Tests for replay command."""

    def test_replay_success(self, cli_runner: CliRunner) -> None:
        """Test successful replay."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.replay_dlq_entry.return_value = True
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["replay", "cmd-123"])

            assert result.exit_code == 0
            assert "Replayed command cmd-123" in result.output

    def test_replay_not_found(self, cli_runner: CliRunner) -> None:
        """Test replay when command not found."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.replay_dlq_entry.return_value = False
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["replay", "cmd-nonexistent"])

            assert result.exit_code == 1
            assert "not found in DLQ" in result.output


class TestCliPurgeDLQ:
    """Tests for purge-dlq command."""

    def test_purge_dlq(self, cli_runner: CliRunner) -> None:
        """Test DLQ purge."""
        with patch("panebus.cli.Admin") as MockAdmin:
            mock_admin = MagicMock()
            mock_admin.purge_dlq.return_value = 5
            MockAdmin.return_value = mock_admin

            result = cli_runner.invoke(main, ["purge-dlq"], input="y\n")

            assert result.exit_code == 0
            assert "Purged 5 entries" in result.output
