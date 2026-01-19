"""Command and event schemas using Pydantic."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Command(BaseModel):
    """A command to be executed by a worker."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: Literal["prompt", "shell", "ping", "shutdown"]
    payload: dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=300_000, ge=1000, le=3_600_000)
    reply_to: str | None = None
    trace_id: str | None = None
    created_at: float = Field(default_factory=time.time)

    @field_validator("payload")
    @classmethod
    def validate_payload_size(cls, v: dict[str, Any]) -> dict[str, Any]:
        """Ensure payload is not too large (1MB limit)."""
        if len(json.dumps(v)) > 1_000_000:
            raise ValueError("Payload too large (max 1MB)")
        return v

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str) -> Command:
        """Deserialize from JSON string."""
        return cls.model_validate_json(data)


class DLQEntry(BaseModel):
    """A dead letter queue entry for failed commands."""

    model_config = ConfigDict(frozen=True)

    original_command: Command
    error: str
    error_type: str
    failed_at: float = Field(default_factory=time.time)
    pane_id: str
    retry_count: int = 0
    permanent: bool = False

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str) -> DLQEntry:
        """Deserialize from JSON string."""
        return cls.model_validate_json(data)


class PaneMeta(BaseModel):
    """Metadata for a registered pane."""

    model_config = ConfigDict(frozen=True)

    pane_id: str
    target: str  # tmux target (e.g., "panebus:0.2")
    role: str
    started_at: float
    status: Literal["running", "shutting_down", "quarantined"]

    @classmethod
    def from_redis(cls, pane_id: str, data: dict[str, str]) -> PaneMeta:
        """Create from Redis hash data."""
        return cls(
            pane_id=pane_id,
            target=data.get("target", ""),
            role=data.get("role", "worker"),
            started_at=float(data.get("started_at", 0)),
            status=data.get("status", "running"),  # type: ignore[arg-type]
        )


# Command type specific payloads
class PromptPayload(BaseModel):
    """Payload for prompt commands."""

    model_config = ConfigDict(frozen=True)

    text: str = Field(min_length=1)
    context: dict[str, Any] = Field(default_factory=dict)


def validate_command(data: str) -> Command:
    """Validate and parse a command from JSON."""
    return Command.from_json(data)
