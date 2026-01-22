"""Workflow management - state machine operations and persistence."""

from __future__ import annotations

from typing import Any

from panebus.config import Config, get_config
from panebus.logging import bind_context, get_logger
from panebus.redis_client import RedisClient
from panebus.schema import (
    PhaseResult,
    Workflow,
    WorkflowPhase,
    WorkflowState,
)

log = get_logger()


class WorkflowNotFoundError(Exception):
    """Raised when a workflow is not found."""


class WorkflowTransitionError(Exception):
    """Raised when an invalid state transition is attempted."""


# Phase to state mappings
PHASE_TO_ACTIVE_STATE: dict[WorkflowPhase, WorkflowState] = {
    WorkflowPhase.REVIEW: WorkflowState.REVIEWING,
    WorkflowPhase.PLAN: WorkflowState.PLANNING,
    WorkflowPhase.WORK: WorkflowState.WORKING,
    WorkflowPhase.COMPOUND: WorkflowState.COMPOUNDING,
}

PHASE_TO_COMPLETE_STATE: dict[WorkflowPhase, WorkflowState] = {
    WorkflowPhase.REVIEW: WorkflowState.REVIEW_COMPLETE,
    WorkflowPhase.PLAN: WorkflowState.PLAN_COMPLETE,
    WorkflowPhase.WORK: WorkflowState.WORK_COMPLETE,
    WorkflowPhase.COMPOUND: WorkflowState.DONE,
}

# Default skills for each phase
PHASE_SKILLS: dict[WorkflowPhase, str] = {
    WorkflowPhase.REVIEW: "/workflows:review",
    WorkflowPhase.PLAN: "/workflows:plan",
    WorkflowPhase.WORK: "/workflows:work",
    WorkflowPhase.COMPOUND: "/workflows:compound",
}


class WorkflowManager:
    """Manages workflow lifecycle and state persistence.

    Responsibilities:
    1. Create and store workflows
    2. Update workflow state transitions
    3. Record phase results
    4. Query workflow status
    """

    def __init__(self, config: Config | None = None):
        self.config = config or get_config()
        self.redis = RedisClient(self.config)

        bind_context(component="workflow_manager")

    def create(
        self,
        request: str,
        working_dir: str | None = None,
        max_retries: int = 3,
    ) -> Workflow:
        """Create a new workflow."""
        workflow = Workflow(
            original_request=request,
            working_dir=working_dir,
            max_retries=max_retries,
        )
        self._save(workflow)

        log.info(
            "workflow_created",
            workflow_id=workflow.id,
            request=request[:100],
        )
        self.redis.emit_event(
            "workflow_created",
            "system",
            {"workflow_id": workflow.id, "request": request[:200]},
        )

        return workflow

    def get(self, workflow_id: str) -> Workflow:
        """Get a workflow by ID."""
        data = self.redis.get_workflow(workflow_id)
        if data is None:
            raise WorkflowNotFoundError(f"Workflow not found: {workflow_id}")
        return Workflow.from_json(data)

    def get_or_none(self, workflow_id: str) -> Workflow | None:
        """Get a workflow by ID, returning None if not found."""
        data = self.redis.get_workflow(workflow_id)
        if data is None:
            return None
        return Workflow.from_json(data)

    def list_all(self) -> list[Workflow]:
        """List all workflows."""
        data = self.redis.list_workflows()
        return [Workflow.from_json(v) for v in data.values()]

    def list_by_state(self, state: WorkflowState) -> list[Workflow]:
        """List workflows in a specific state."""
        return [w for w in self.list_all() if w.state == state]

    def list_active(self) -> list[Workflow]:
        """List all non-terminal workflows."""
        terminal_states = {WorkflowState.DONE, WorkflowState.FAILED}
        return [w for w in self.list_all() if w.state not in terminal_states]

    def delete(self, workflow_id: str) -> None:
        """Delete a workflow."""
        self.redis.delete_workflow(workflow_id)
        log.info("workflow_deleted", workflow_id=workflow_id)

    def _save(self, workflow: Workflow) -> None:
        """Save workflow to Redis."""
        self.redis.save_workflow(workflow.id, workflow.to_json())

    # State transitions

    def start_phase(self, workflow_id: str, phase: WorkflowPhase) -> Workflow:
        """Start a workflow phase.

        Transitions the workflow to the active state for the phase.
        """
        workflow = self.get(workflow_id)
        active_state = PHASE_TO_ACTIVE_STATE[phase]

        if not workflow.can_transition_to(active_state):
            raise WorkflowTransitionError(
                f"Cannot start {phase.value}: workflow is in {workflow.state.value}"
            )

        workflow.transition_to(active_state)
        self._save(workflow)

        log.info(
            "workflow_phase_started",
            workflow_id=workflow_id,
            phase=phase.value,
            state=workflow.state.value,
        )
        self.redis.emit_event(
            "workflow_phase_started",
            "system",
            {"workflow_id": workflow_id, "phase": phase.value},
        )

        return workflow

    def complete_phase(
        self,
        workflow_id: str,
        phase: WorkflowPhase,
        result: PhaseResult,
    ) -> Workflow:
        """Complete a workflow phase with results.

        Records the phase result and transitions to the next state.
        """
        workflow = self.get(workflow_id)

        # Record the result
        workflow.record_phase_result(result)

        if result.success:
            # Transition to complete state
            complete_state = PHASE_TO_COMPLETE_STATE[phase]
            if workflow.can_transition_to(complete_state):
                workflow.transition_to(complete_state)
        else:
            # Check if we've exceeded retries
            if workflow.current_phase_retries >= workflow.max_retries:
                workflow.transition_to(WorkflowState.FAILED)

        self._save(workflow)

        log.info(
            "workflow_phase_completed",
            workflow_id=workflow_id,
            phase=phase.value,
            success=result.success,
            state=workflow.state.value,
        )
        self.redis.emit_event(
            "workflow_phase_completed",
            "system",
            {
                "workflow_id": workflow_id,
                "phase": phase.value,
                "success": result.success,
                "state": workflow.state.value,
            },
        )

        return workflow

    def fail(self, workflow_id: str, error: str, phase: WorkflowPhase | None = None) -> Workflow:
        """Mark a workflow as failed."""
        workflow = self.get(workflow_id)
        workflow.error = error
        workflow.error_phase = phase
        workflow.transition_to(WorkflowState.FAILED)
        self._save(workflow)

        log.error(
            "workflow_failed",
            workflow_id=workflow_id,
            error=error,
            phase=phase.value if phase else None,
        )
        self.redis.emit_event(
            "workflow_failed",
            "system",
            {
                "workflow_id": workflow_id,
                "error": error,
                "phase": phase.value if phase else None,
            },
        )

        return workflow

    def mark_done(self, workflow_id: str) -> Workflow:
        """Mark a workflow as done (skip compound phase)."""
        workflow = self.get(workflow_id)
        if workflow.can_transition_to(WorkflowState.DONE):
            workflow.transition_to(WorkflowState.DONE)
            self._save(workflow)

            log.info("workflow_done", workflow_id=workflow_id)
            self.redis.emit_event(
                "workflow_done",
                "system",
                {"workflow_id": workflow_id},
            )

        return workflow

    # Query helpers

    def get_next_phase(self, workflow: Workflow) -> WorkflowPhase | None:
        """Determine the next phase for a workflow based on its state."""
        state_to_next: dict[WorkflowState, WorkflowPhase | None] = {
            WorkflowState.PENDING: WorkflowPhase.REVIEW,
            WorkflowState.REVIEW_COMPLETE: WorkflowPhase.PLAN,
            WorkflowState.PLAN_COMPLETE: WorkflowPhase.WORK,
            WorkflowState.WORK_COMPLETE: WorkflowPhase.COMPOUND,
        }
        return state_to_next.get(workflow.state)

    def get_skill_for_phase(self, phase: WorkflowPhase) -> str:
        """Get the default skill for a phase."""
        return PHASE_SKILLS[phase]

    def get_status(self, workflow_id: str) -> dict[str, Any]:
        """Get detailed workflow status."""
        workflow = self.get(workflow_id)

        return {
            "id": workflow.id,
            "state": workflow.state.value,
            "original_request": workflow.original_request[:200],
            "has_review": workflow.review_output is not None,
            "has_plan": workflow.plan_output is not None,
            "has_work": workflow.work_output is not None,
            "has_compound": workflow.compound_output is not None,
            "phase_count": len(workflow.phase_results),
            "retries": workflow.current_phase_retries,
            "error": workflow.error,
            "error_phase": workflow.error_phase.value if workflow.error_phase else None,
            "created_at": workflow.created_at,
            "updated_at": workflow.updated_at,
            "completed_at": workflow.completed_at,
        }

    def get_system_status(self) -> dict[str, Any]:
        """Get overall workflow system status."""
        workflows = self.list_all()

        state_counts: dict[str, int] = {}
        for w in workflows:
            state_counts[w.state.value] = state_counts.get(w.state.value, 0) + 1

        return {
            "total_workflows": len(workflows),
            "active_workflows": len(self.list_active()),
            "by_state": state_counts,
        }
