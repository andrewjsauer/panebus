"""Command and event schemas using Pydantic."""

from __future__ import annotations

import json
import time
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Workflow Orchestration Types


class WorkflowState(str, Enum):
    """Workflow execution states."""

    PENDING = "pending"
    REVIEWING = "reviewing"
    REVIEW_COMPLETE = "review_complete"
    PLANNING = "planning"
    PLAN_COMPLETE = "plan_complete"
    WORKING = "working"
    WORK_COMPLETE = "work_complete"
    COMPOUNDING = "compounding"
    DONE = "done"
    FAILED = "failed"


class WorkflowPhase(str, Enum):
    """Phases in the workflow pipeline."""

    REVIEW = "review"
    PLAN = "plan"
    WORK = "work"
    COMPOUND = "compound"


# State transitions
WORKFLOW_TRANSITIONS: dict[WorkflowState, list[WorkflowState]] = {
    WorkflowState.PENDING: [WorkflowState.REVIEWING, WorkflowState.FAILED],
    WorkflowState.REVIEWING: [WorkflowState.REVIEW_COMPLETE, WorkflowState.FAILED],
    WorkflowState.REVIEW_COMPLETE: [WorkflowState.PLANNING, WorkflowState.FAILED],
    WorkflowState.PLANNING: [WorkflowState.PLAN_COMPLETE, WorkflowState.FAILED],
    WorkflowState.PLAN_COMPLETE: [WorkflowState.WORKING, WorkflowState.FAILED],
    WorkflowState.WORKING: [WorkflowState.WORK_COMPLETE, WorkflowState.FAILED],
    WorkflowState.WORK_COMPLETE: [
        WorkflowState.COMPOUNDING,
        WorkflowState.DONE,
        WorkflowState.FAILED,
    ],
    WorkflowState.COMPOUNDING: [WorkflowState.DONE, WorkflowState.FAILED],
    WorkflowState.DONE: [],
    WorkflowState.FAILED: [],
}


class PhaseResult(BaseModel):
    """Result from a workflow phase execution."""

    model_config = ConfigDict(frozen=True)

    phase: WorkflowPhase
    success: bool
    output: str
    error: str | None = None
    started_at: float
    completed_at: float
    retry_count: int = 0


class Workflow(BaseModel):
    """A workflow task that progresses through phases."""

    model_config = ConfigDict(frozen=False)  # Mutable for state updates

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    state: WorkflowState = WorkflowState.PENDING
    original_request: str
    working_dir: str | None = None

    # Phase outputs
    review_output: str | None = None
    plan_output: str | None = None
    work_output: str | None = None
    compound_output: str | None = None

    # Phase results with metadata
    phase_results: list[PhaseResult] = Field(default_factory=list)

    # Retry tracking
    current_phase_retries: int = 0
    max_retries: int = 3

    # Timestamps
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)
    completed_at: float | None = None

    # Error tracking
    error: str | None = None
    error_phase: WorkflowPhase | None = None

    def can_transition_to(self, new_state: WorkflowState) -> bool:
        """Check if transition to new state is valid."""
        return new_state in WORKFLOW_TRANSITIONS.get(self.state, [])

    def transition_to(self, new_state: WorkflowState) -> None:
        """Transition to a new state."""
        if not self.can_transition_to(new_state):
            raise ValueError(f"Invalid transition: {self.state} -> {new_state}")
        self.state = new_state
        self.updated_at = time.time()
        if new_state in (WorkflowState.DONE, WorkflowState.FAILED):
            self.completed_at = time.time()

    def record_phase_result(self, result: PhaseResult) -> None:
        """Record a phase result and update corresponding output."""
        self.phase_results.append(result)
        self.updated_at = time.time()

        if result.success:
            self.current_phase_retries = 0
            if result.phase == WorkflowPhase.REVIEW:
                self.review_output = result.output
            elif result.phase == WorkflowPhase.PLAN:
                self.plan_output = result.output
            elif result.phase == WorkflowPhase.WORK:
                self.work_output = result.output
            elif result.phase == WorkflowPhase.COMPOUND:
                self.compound_output = result.output
        else:
            self.current_phase_retries += 1
            if self.current_phase_retries >= self.max_retries:
                self.error = result.error
                self.error_phase = result.phase

    def get_phase_context(self, phase: WorkflowPhase) -> dict[str, Any]:
        """Get context for a specific phase based on previous outputs."""
        context: dict[str, Any] = {
            "workflow_id": self.id,
            "original_request": self.original_request,
        }
        if self.working_dir:
            context["working_dir"] = self.working_dir

        if phase == WorkflowPhase.PLAN:
            context["review_findings"] = self.review_output
        elif phase == WorkflowPhase.WORK:
            context["review_findings"] = self.review_output
            context["plan"] = self.plan_output
        elif phase == WorkflowPhase.COMPOUND:
            context["review_findings"] = self.review_output
            context["plan"] = self.plan_output
            context["work_output"] = self.work_output

        return context

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str) -> Workflow:
        """Deserialize from JSON string."""
        return cls.model_validate_json(data)


class WorkflowCommand(BaseModel):
    """Command payload for workflow-related commands."""

    model_config = ConfigDict(frozen=True)

    workflow_id: str
    phase: WorkflowPhase
    skill: str  # e.g., "/workflows:review", "/workflows:plan"
    context: dict[str, Any] = Field(default_factory=dict)


class Command(BaseModel):
    """A command to be executed by a worker."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: Literal["prompt", "ping", "shutdown", "workflow"]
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


class CommandResponse(BaseModel):
    """Response from a command execution."""

    model_config = ConfigDict(frozen=True)

    command_id: str
    success: bool
    output: str = ""
    error: str | None = None
    pane_id: str
    completed_at: float = Field(default_factory=time.time)

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str) -> CommandResponse:
        """Deserialize from JSON string."""
        return cls.model_validate_json(data)


def validate_command(data: str) -> Command:
    """Validate and parse a command from JSON."""
    return Command.from_json(data)
