"""Tests for Workflow component."""

from __future__ import annotations

import time

import pytest

from panebus.redis_client import RedisClient
from panebus.schema import (
    PhaseResult,
    Workflow,
    WorkflowPhase,
    WorkflowState,
)
from panebus.workflow import (
    WorkflowManager,
    WorkflowNotFoundError,
    WorkflowTransitionError,
)


class TestWorkflowModel:
    """Tests for the Workflow data model."""

    def test_workflow_creation(self) -> None:
        """Test creating a workflow."""
        workflow = Workflow(original_request="Add user authentication")
        assert workflow.state == WorkflowState.PENDING
        assert workflow.original_request == "Add user authentication"
        assert workflow.id is not None
        assert workflow.created_at > 0

    def test_workflow_state_transitions(self) -> None:
        """Test valid state transitions."""
        workflow = Workflow(original_request="Test task")

        # Valid transition: PENDING -> REVIEWING
        assert workflow.can_transition_to(WorkflowState.REVIEWING)
        workflow.transition_to(WorkflowState.REVIEWING)
        assert workflow.state == WorkflowState.REVIEWING

        # Valid transition: REVIEWING -> REVIEW_COMPLETE
        assert workflow.can_transition_to(WorkflowState.REVIEW_COMPLETE)
        workflow.transition_to(WorkflowState.REVIEW_COMPLETE)
        assert workflow.state == WorkflowState.REVIEW_COMPLETE

    def test_workflow_invalid_transition(self) -> None:
        """Test invalid state transition raises error."""
        workflow = Workflow(original_request="Test task")

        # Invalid: PENDING -> DONE (skipping phases)
        assert not workflow.can_transition_to(WorkflowState.DONE)
        with pytest.raises(ValueError, match="Invalid transition"):
            workflow.transition_to(WorkflowState.DONE)

    def test_workflow_can_always_fail(self) -> None:
        """Test workflow can transition to FAILED from any non-terminal state."""
        for initial_state in WorkflowState:
            if initial_state not in (WorkflowState.DONE, WorkflowState.FAILED):
                workflow = Workflow(original_request="Test")
                workflow.state = initial_state  # Directly set for testing
                assert workflow.can_transition_to(WorkflowState.FAILED)

    def test_workflow_phase_result_recording(self) -> None:
        """Test recording phase results."""
        workflow = Workflow(original_request="Test task")

        result = PhaseResult(
            phase=WorkflowPhase.REVIEW,
            success=True,
            output="Review findings here",
            started_at=time.time() - 10,
            completed_at=time.time(),
        )

        workflow.record_phase_result(result)

        assert len(workflow.phase_results) == 1
        assert workflow.review_output == "Review findings here"

    def test_workflow_phase_context(self) -> None:
        """Test getting phase context."""
        workflow = Workflow(
            original_request="Add auth",
            working_dir="/project",
            review_output="Found patterns X, Y, Z",
            plan_output="1. Create auth module\n2. Add middleware",
        )

        # Context for WORK should include review and plan
        context = workflow.get_phase_context(WorkflowPhase.WORK)

        assert context["original_request"] == "Add auth"
        assert context["working_dir"] == "/project"
        assert context["review_findings"] == "Found patterns X, Y, Z"
        assert context["plan"] == "1. Create auth module\n2. Add middleware"

    def test_workflow_serialization(self) -> None:
        """Test workflow JSON serialization."""
        workflow = Workflow(original_request="Test task")
        workflow.review_output = "Some findings"

        json_str = workflow.to_json()
        restored = Workflow.from_json(json_str)

        assert restored.id == workflow.id
        assert restored.original_request == workflow.original_request
        assert restored.review_output == workflow.review_output


class TestWorkflowManager:
    """Tests for WorkflowManager operations."""

    def test_create_workflow(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test creating a workflow."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Add user authentication", working_dir="/project")

        assert workflow.state == WorkflowState.PENDING
        assert workflow.original_request == "Add user authentication"
        assert workflow.working_dir == "/project"

        # Verify it was saved
        saved = redis_client.get_workflow(workflow.id)
        assert saved is not None

    def test_get_workflow(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting a workflow."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        created = mgr.create("Test task")
        retrieved = mgr.get(created.id)

        assert retrieved.id == created.id
        assert retrieved.original_request == created.original_request

    def test_get_workflow_not_found(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting a non-existent workflow raises error."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        with pytest.raises(WorkflowNotFoundError):
            mgr.get("nonexistent-id")

    def test_list_workflows(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test listing all workflows."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        mgr.create("Task 1")
        mgr.create("Task 2")
        mgr.create("Task 3")

        workflows = mgr.list_all()
        assert len(workflows) == 3

    def test_list_active_workflows(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test listing active (non-terminal) workflows."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        w1 = mgr.create("Task 1")
        w2 = mgr.create("Task 2")
        mgr.create("Task 3")

        # Mark w1 and w2 as failed (PENDING can only go to REVIEWING or FAILED)
        # PENDING -> DONE is not a valid transition per the state machine
        mgr.fail(w1.id, "Test error 1")
        mgr.fail(w2.id, "Test error 2")

        active = mgr.list_active()
        assert len(active) == 1

    def test_start_phase(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test starting a workflow phase."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")
        workflow = mgr.start_phase(workflow.id, WorkflowPhase.REVIEW)

        assert workflow.state == WorkflowState.REVIEWING

    def test_start_phase_invalid_transition(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test starting a phase with invalid state transition."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")

        # Try to start PLAN phase before REVIEW (invalid)
        with pytest.raises(WorkflowTransitionError):
            mgr.start_phase(workflow.id, WorkflowPhase.PLAN)

    def test_complete_phase_success(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test completing a phase successfully."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")
        workflow = mgr.start_phase(workflow.id, WorkflowPhase.REVIEW)

        result = PhaseResult(
            phase=WorkflowPhase.REVIEW,
            success=True,
            output="Found auth patterns",
            started_at=time.time() - 5,
            completed_at=time.time(),
        )

        workflow = mgr.complete_phase(workflow.id, WorkflowPhase.REVIEW, result)

        assert workflow.state == WorkflowState.REVIEW_COMPLETE
        assert workflow.review_output == "Found auth patterns"

    def test_complete_phase_failure(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test completing a phase with failure."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task", max_retries=2)
        workflow = mgr.start_phase(workflow.id, WorkflowPhase.REVIEW)

        # First failure
        result = PhaseResult(
            phase=WorkflowPhase.REVIEW,
            success=False,
            output="",
            error="Worker timeout",
            started_at=time.time() - 5,
            completed_at=time.time(),
        )

        workflow = mgr.complete_phase(workflow.id, WorkflowPhase.REVIEW, result)

        # Should still be in REVIEWING state for retry
        assert workflow.state == WorkflowState.REVIEWING
        assert workflow.current_phase_retries == 1

    def test_complete_phase_max_retries_exceeded(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test phase fails permanently after max retries."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task", max_retries=2)
        workflow = mgr.start_phase(workflow.id, WorkflowPhase.REVIEW)

        # Fail max_retries times
        for _ in range(2):
            result = PhaseResult(
                phase=WorkflowPhase.REVIEW,
                success=False,
                output="",
                error="Worker timeout",
                started_at=time.time() - 5,
                completed_at=time.time(),
            )
            workflow = mgr.complete_phase(workflow.id, WorkflowPhase.REVIEW, result)

        assert workflow.state == WorkflowState.FAILED
        assert workflow.error == "Worker timeout"
        assert workflow.error_phase == WorkflowPhase.REVIEW

    def test_fail_workflow(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test explicitly failing a workflow."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")
        workflow = mgr.fail(workflow.id, "Manual abort", WorkflowPhase.REVIEW)

        assert workflow.state == WorkflowState.FAILED
        assert workflow.error == "Manual abort"
        assert workflow.error_phase == WorkflowPhase.REVIEW

    def test_mark_done(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test marking workflow as done."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")

        # Advance to WORK_COMPLETE
        workflow.state = WorkflowState.WORK_COMPLETE
        redis_client.save_workflow(workflow.id, workflow.to_json())

        workflow = mgr.mark_done(workflow.id)
        assert workflow.state == WorkflowState.DONE
        assert workflow.completed_at is not None

    def test_get_next_phase(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test determining next phase."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")

        # PENDING -> REVIEW
        assert mgr.get_next_phase(workflow) == WorkflowPhase.REVIEW

        # REVIEW_COMPLETE -> PLAN
        workflow.state = WorkflowState.REVIEW_COMPLETE
        assert mgr.get_next_phase(workflow) == WorkflowPhase.PLAN

        # WORK_COMPLETE -> COMPOUND
        workflow.state = WorkflowState.WORK_COMPLETE
        assert mgr.get_next_phase(workflow) == WorkflowPhase.COMPOUND

        # DONE -> None
        workflow.state = WorkflowState.DONE
        assert mgr.get_next_phase(workflow) is None

    def test_get_workflow_status(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting workflow status."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")
        workflow.review_output = "Findings"
        redis_client.save_workflow(workflow.id, workflow.to_json())

        status = mgr.get_status(workflow.id)

        assert status["id"] == workflow.id
        assert status["state"] == "pending"
        assert status["has_review"] is True
        assert status["has_plan"] is False

    def test_delete_workflow(
        self, redis_client: RedisClient, test_config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test deleting a workflow."""
        mgr = WorkflowManager(test_config)
        monkeypatch.setattr(mgr, "redis", redis_client)

        workflow = mgr.create("Test task")
        workflow_id = workflow.id

        mgr.delete(workflow_id)

        assert mgr.get_or_none(workflow_id) is None
