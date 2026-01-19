"""Tests for command and event schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from panebus.schema import Command, DLQEntry, PaneMeta, PromptPayload


class TestCommand:
    """Tests for Command schema."""

    def test_create_ping_command(self) -> None:
        """Test creating a ping command."""
        cmd = Command(type="ping")
        assert cmd.type == "ping"
        assert cmd.id is not None
        assert cmd.payload == {}
        assert cmd.timeout_ms == 300_000

    def test_create_prompt_command(self) -> None:
        """Test creating a prompt command."""
        cmd = Command(
            type="prompt",
            payload={"text": "Hello, agent!"},
            timeout_ms=60_000,
        )
        assert cmd.type == "prompt"
        assert cmd.payload["text"] == "Hello, agent!"
        assert cmd.timeout_ms == 60_000

    def test_command_serialization(self) -> None:
        """Test command JSON serialization/deserialization."""
        cmd = Command(type="ping", trace_id="trace-123")

        json_str = cmd.to_json()
        restored = Command.from_json(json_str)

        assert restored.id == cmd.id
        assert restored.type == cmd.type
        assert restored.trace_id == "trace-123"

    def test_payload_size_limit(self) -> None:
        """Test that oversized payloads are rejected."""
        large_payload = {"data": "x" * 1_100_000}  # Over 1MB

        with pytest.raises(ValidationError) as exc_info:
            Command(type="prompt", payload=large_payload)

        assert "Payload too large" in str(exc_info.value)

    def test_timeout_bounds(self) -> None:
        """Test timeout_ms validation bounds."""
        # Too small
        with pytest.raises(ValidationError):
            Command(type="ping", timeout_ms=500)

        # Too large
        with pytest.raises(ValidationError):
            Command(type="ping", timeout_ms=4_000_000)

        # Valid boundaries
        cmd_min = Command(type="ping", timeout_ms=1000)
        assert cmd_min.timeout_ms == 1000

        cmd_max = Command(type="ping", timeout_ms=3_600_000)
        assert cmd_max.timeout_ms == 3_600_000

    def test_invalid_type(self) -> None:
        """Test that invalid command types are rejected."""
        with pytest.raises(ValidationError):
            Command(type="invalid_type")  # type: ignore[arg-type]

    def test_command_immutable(self) -> None:
        """Test that commands are immutable (frozen)."""
        cmd = Command(type="ping")

        with pytest.raises(ValidationError):
            cmd.type = "prompt"  # type: ignore[misc]


class TestDLQEntry:
    """Tests for DLQEntry schema."""

    def test_create_dlq_entry(self) -> None:
        """Test creating a DLQ entry."""
        cmd = Command(type="prompt", payload={"text": "test"})
        entry = DLQEntry(
            original_command=cmd,
            error="TimeoutError: execution exceeded limit",
            error_type="timeout",
            pane_id="%12",
        )

        assert entry.original_command.id == cmd.id
        assert entry.error_type == "timeout"
        assert entry.pane_id == "%12"
        assert entry.retry_count == 0
        assert entry.permanent is False

    def test_dlq_serialization(self) -> None:
        """Test DLQ entry JSON serialization."""
        cmd = Command(type="ping")
        entry = DLQEntry(
            original_command=cmd,
            error="Connection failed",
            error_type="connection",
            pane_id="%5",
            retry_count=2,
        )

        json_str = entry.to_json()
        restored = DLQEntry.from_json(json_str)

        assert restored.original_command.id == cmd.id
        assert restored.error == "Connection failed"
        assert restored.retry_count == 2


class TestPaneMeta:
    """Tests for PaneMeta schema."""

    def test_create_from_redis(self) -> None:
        """Test creating PaneMeta from Redis hash data."""
        redis_data = {
            "target": "panebus:0.2",
            "role": "worker-vision",
            "started_at": "1705660800.0",
            "status": "running",
        }

        meta = PaneMeta.from_redis("%12", redis_data)

        assert meta.pane_id == "%12"
        assert meta.target == "panebus:0.2"
        assert meta.role == "worker-vision"
        assert meta.started_at == 1705660800.0
        assert meta.status == "running"

    def test_pane_meta_with_missing_fields(self) -> None:
        """Test PaneMeta handles missing fields gracefully."""
        redis_data = {
            "target": "panebus:0.1",
        }

        meta = PaneMeta.from_redis("%5", redis_data)

        assert meta.pane_id == "%5"
        assert meta.target == "panebus:0.1"
        assert meta.role == "worker"  # default
        assert meta.status == "running"  # default


class TestPromptPayload:
    """Tests for PromptPayload schema."""

    def test_valid_prompt(self) -> None:
        """Test creating a valid prompt payload."""
        payload = PromptPayload(text="What is the meaning of life?")
        assert payload.text == "What is the meaning of life?"
        assert payload.context == {}

    def test_prompt_with_context(self) -> None:
        """Test prompt payload with context."""
        payload = PromptPayload(
            text="Summarize this",
            context={"file": "readme.md", "line": 42},
        )
        assert payload.context["file"] == "readme.md"

    def test_empty_prompt_rejected(self) -> None:
        """Test that empty prompts are rejected."""
        with pytest.raises(ValidationError):
            PromptPayload(text="")
