"""Tests for Worker component."""

from __future__ import annotations

import signal
import subprocess
import threading
from unittest.mock import MagicMock, patch

import pytest

from panebus.config import Config
from panebus.redis_client import RedisClient
from panebus.schema import Command
from panebus.worker import Worker, get_pane_id


class TestWorkerInitialization:
    """Tests for Worker initialization."""

    def test_worker_init(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test Worker construction."""
        worker = Worker(pane_id="%1", role="processor")
        monkeypatch.setattr(worker, "redis", redis_client)

        assert worker.pane_id == "%1"
        assert worker.role == "processor"
        assert worker.current_command is None
        assert not worker._shutdown_requested.is_set()

    def test_worker_default_role(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test Worker uses default role."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        assert worker.role == "worker"

    def test_worker_custom_config(
        self, test_config: Config, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test Worker with custom config."""
        worker = Worker(pane_id="%1", config=test_config)
        monkeypatch.setattr(worker, "redis", redis_client)

        assert worker.config == test_config


class TestWorkerCurrentCommand:
    """Tests for current command thread-safety."""

    def test_current_command_getter_setter(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test thread-safe current command access."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        cmd = Command(type="ping")

        # Initially None
        assert worker.current_command is None

        # Set command
        worker.current_command = cmd
        assert worker.current_command == cmd

        # Clear command
        worker.current_command = None
        assert worker.current_command is None


class TestWorkerHeartbeat:
    """Tests for heartbeat functionality."""

    def test_heartbeat_loop_sends_heartbeat(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test heartbeat loop sends heartbeats."""
        worker = Worker(pane_id="%1", config=test_config)
        monkeypatch.setattr(worker, "redis", redis_client)

        # Run heartbeat once
        worker.redis.heartbeat(worker.pane_id)

        # Verify heartbeat was recorded
        assert redis_client.check_heartbeat("%1") is True

    def test_heartbeat_loop_stops_on_shutdown(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test heartbeat loop stops when shutdown is requested."""
        worker = Worker(pane_id="%1", config=test_config)
        monkeypatch.setattr(worker, "redis", redis_client)

        # Set shutdown flag
        worker._shutdown_requested.set()

        # Start heartbeat thread - should exit quickly
        thread = threading.Thread(target=worker._heartbeat_loop, daemon=True)
        thread.start()
        thread.join(timeout=2.0)

        assert not thread.is_alive()


class TestWorkerCommandExecution:
    """Tests for command execution."""

    def test_execute_ping(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test executing a ping command."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        cmd = Command(type="ping")
        result = worker._execute(cmd)

        assert result == "pong"

    def test_execute_shutdown(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test executing a shutdown command."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        cmd = Command(type="shutdown")
        result = worker._execute(cmd)

        assert result == "shutting_down"
        assert worker._shutdown_requested.is_set()

    def test_execute_prompt(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test executing a prompt command invokes Claude CLI."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        # Mock subprocess.Popen for streaming output
        mock_process = MagicMock()
        mock_process.returncode = 0
        mock_process.poll.side_effect = [None, 0]  # Running, then done
        mock_process.stdout.readline.side_effect = [
            "Claude response: processed your prompt\n",
            "",  # Empty string signals EOF
        ]
        mock_process.stdout.read.return_value = ""

        with patch("panebus.worker.subprocess.Popen", return_value=mock_process) as mock_popen:
            with patch("shutil.which", return_value=None):  # Skip script command
                cmd = Command(type="prompt", payload={"text": "Hello, agent!"})
                result = worker._execute(cmd)

                # Verify Claude was called with correct args
                mock_popen.assert_called_once()
                call_args = mock_popen.call_args
                assert call_args[0][0][0] == "claude"
                assert "--dangerously-skip-permissions" in call_args[0][0]
                assert "-p" in call_args[0][0]
                assert "Hello, agent!" in call_args[0][0]

        assert "Claude response" in result


class TestWorkerDLQ:
    """Tests for dead letter queue handling."""

    def test_send_to_dlq(self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test sending failed command to DLQ."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        cmd = Command(type="ping")
        cmd_json = cmd.to_json()

        worker._send_to_dlq(cmd_json, "Test error", "TestError")

        # Verify in DLQ
        dlq_entries = redis_client.get_dlq(10)
        assert len(dlq_entries) == 1
        assert "Test error" in dlq_entries[0]


class TestWorkerSignalHandling:
    """Tests for signal handling."""

    def test_handle_signal_sets_shutdown(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test signal handler sets shutdown flag."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        # Register pane first
        redis_client.register_pane("%1", "panebus:0.1", "worker")

        # Simulate signal
        worker._handle_signal(signal.SIGTERM, None)

        assert worker._shutdown_requested.is_set()

        # Verify status was updated
        meta = redis_client.get_pane_meta("%1")
        assert meta["status"] == "shutting_down"


class TestWorkerGracefulShutdown:
    """Tests for graceful shutdown."""

    def test_graceful_shutdown_deregisters(
        self, redis_client: RedisClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test graceful shutdown deregisters the pane."""
        worker = Worker(pane_id="%1")
        monkeypatch.setattr(worker, "redis", redis_client)

        # Register pane first
        redis_client.register_pane("%1", "panebus:0.1", "worker")
        assert "%1" in redis_client.get_active_panes()

        # Shutdown
        worker._graceful_shutdown()

        # Should be deregistered
        assert "%1" not in redis_client.get_active_panes()


class TestGetPaneId:
    """Tests for get_pane_id function."""

    def test_get_pane_id_outside_tmux(self) -> None:
        """Test get_pane_id returns standalone ID when not in tmux."""
        with patch("panebus.worker.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.CalledProcessError(1, "tmux")

            pane_id = get_pane_id()

            assert pane_id.startswith("standalone-")
            assert len(pane_id) > len("standalone-")

    def test_get_pane_id_in_tmux(self) -> None:
        """Test get_pane_id returns tmux pane ID when in tmux."""
        with patch("panebus.worker.subprocess.run") as mock_run:
            mock_result = MagicMock()
            mock_result.stdout = "%5\n"
            mock_run.return_value = mock_result

            pane_id = get_pane_id()

            assert pane_id == "%5"
