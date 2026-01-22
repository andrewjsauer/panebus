"""Tests for Orchestrator component."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

import pytest

from panebus.config import Config
from panebus.orchestrator import (
    PHASE_ROLES,
    Orchestrator,
    OrchestratorError,
    WorkerNotFoundError,
    WorkerTimeoutError,
)
from panebus.redis_client import RedisClient
from panebus.schema import (
    CommandResponse,
    WorkflowPhase,
    WorkflowState,
)
from panebus.workflow import WorkflowManager


class TestOrchestratorSubmit:
    """Tests for Orchestrator workflow submission."""

    def test_submit_workflow(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test submitting a workflow."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.submit_workflow(
            "Add user authentication",
            working_dir="/project",
        )

        assert workflow.state == WorkflowState.PENDING
        assert workflow.original_request == "Add user authentication"
        assert workflow.working_dir == "/project"

    def test_submit_and_run(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test submit and run convenience method."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        # Mock run_workflow to skip actual execution
        mock_run = MagicMock(return_value=orchestrator.workflow_mgr.create("test"))
        monkeypatch.setattr(orchestrator, "run_workflow", mock_run)

        orchestrator.submit_and_run("Test task")

        mock_run.assert_called_once()


class TestOrchestratorWorkerDiscovery:
    """Tests for worker discovery."""

    def test_find_worker_by_role(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test finding a worker by role."""
        redis_client.register_pane("%1", "panebus:0.0", "orchestrator")
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")
        redis_client.register_pane("%3", "panebus:0.2", "worker")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)

        pane_id = orchestrator._find_worker("reviewer")
        assert pane_id == "%2"

    def test_find_worker_not_found(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test finding a worker when none available."""
        redis_client.register_pane("%1", "panebus:0.0", "orchestrator")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)

        pane_id = orchestrator._find_worker("reviewer")
        assert pane_id is None

    def test_find_worker_skips_full_queue(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test worker discovery skips panes with full queues."""
        redis_client.register_pane("%1", "panebus:0.0", "reviewer")

        # Fill queue to limit
        for i in range(test_config.max_queue_depth):
            redis_client.push_command("%1", f'{{"id": "{i}", "type": "ping"}}')

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)

        pane_id = orchestrator._find_worker("reviewer")
        assert pane_id is None


class TestOrchestratorDispatch:
    """Tests for command dispatch and response handling."""

    def test_dispatch_and_wait_success(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test successful dispatch and wait for response."""
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        # Create a workflow
        workflow = orchestrator.workflow_mgr.create("Test task")

        # Mock wait_for_response to return a valid response
        response = CommandResponse(
            command_id="test-cmd-id",
            success=True,
            output="Review findings here",
            pane_id="%2",
        )

        def mock_wait(channel: str, timeout: float) -> str:
            return response.to_json()

        monkeypatch.setattr(redis_client, "wait_for_response", mock_wait)

        # Call dispatch_and_wait
        output = orchestrator._dispatch_and_wait(
            workflow.id,
            WorkflowPhase.REVIEW,
            {"original_request": "Test task"},
        )

        assert output == "Review findings here"

    def test_dispatch_and_wait_no_worker(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatch when no worker available."""
        # No workers registered

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task")

        with pytest.raises(WorkerNotFoundError):
            orchestrator._dispatch_and_wait(
                workflow.id,
                WorkflowPhase.REVIEW,
                {"original_request": "Test task"},
            )

    def test_dispatch_and_wait_timeout(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatch with timeout."""
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task")

        # Mock wait_for_response to return None (timeout)
        monkeypatch.setattr(redis_client, "wait_for_response", lambda c, t: None)

        with pytest.raises(WorkerTimeoutError):
            orchestrator._dispatch_and_wait(
                workflow.id,
                WorkflowPhase.REVIEW,
                {"original_request": "Test task"},
            )

    def test_dispatch_and_wait_worker_error(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test dispatch when worker returns error."""
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task")

        # Mock wait_for_response to return error response
        response = CommandResponse(
            command_id="test-cmd-id",
            success=False,
            output="",
            error="Worker crashed",
            pane_id="%2",
        )
        monkeypatch.setattr(
            redis_client, "wait_for_response", lambda c, t: response.to_json()
        )

        with pytest.raises(OrchestratorError, match="Worker returned error"):
            orchestrator._dispatch_and_wait(
                workflow.id,
                WorkflowPhase.REVIEW,
                {"original_request": "Test task"},
            )


class TestOrchestratorValidation:
    """Tests for output validation."""

    def test_validation_proceed(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test validation returns PROCEED."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Add user authentication")

        # Mock Claude call
        mock_result = MagicMock()
        mock_result.stdout = "PROCEED"
        mock_result.returncode = 0

        with patch("subprocess.run", return_value=mock_result):
            decision = orchestrator._validate_output(
                workflow,
                WorkflowPhase.REVIEW,
                "Found authentication patterns in existing code",
            )

        assert decision == "PROCEED"

    def test_validation_retry(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test validation returns RETRY."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Add user authentication")

        mock_result = MagicMock()
        mock_result.stdout = "RETRY - output doesn't address the request"
        mock_result.returncode = 0

        with patch("subprocess.run", return_value=mock_result):
            decision = orchestrator._validate_output(
                workflow,
                WorkflowPhase.REVIEW,
                "Unrelated output",
            )

        assert decision == "RETRY"

    def test_validation_abort(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test validation returns ABORT."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Add user authentication")

        mock_result = MagicMock()
        mock_result.stdout = "ABORT - fundamental misunderstanding"
        mock_result.returncode = 0

        with patch("subprocess.run", return_value=mock_result):
            decision = orchestrator._validate_output(
                workflow,
                WorkflowPhase.REVIEW,
                "Completely wrong output",
            )

        assert decision == "ABORT"

    def test_validation_error_defaults_to_proceed(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test validation error defaults to PROCEED."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Add user authentication")

        # Mock Claude call to raise exception
        with patch("subprocess.run", side_effect=Exception("Claude not available")):
            decision = orchestrator._validate_output(
                workflow,
                WorkflowPhase.REVIEW,
                "Some output",
            )

        assert decision == "PROCEED"


class TestOrchestratorPhaseExecution:
    """Tests for phase execution."""

    def test_execute_phase_success(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test successful phase execution."""
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task")

        # Mock dispatch_and_wait
        monkeypatch.setattr(
            orchestrator, "_dispatch_and_wait", lambda wid, phase, ctx: "Review output"
        )

        # Mock validation
        monkeypatch.setattr(
            orchestrator, "_validate_output", lambda w, p, o: "PROCEED"
        )

        workflow = orchestrator._execute_phase(workflow, WorkflowPhase.REVIEW)

        assert workflow.state == WorkflowState.REVIEW_COMPLETE
        assert workflow.review_output == "Review output"

    def test_execute_phase_validation_retry(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test phase execution with validation retry."""
        redis_client.register_pane("%2", "panebus:0.1", "reviewer")

        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task", max_retries=2)

        # Mock dispatch_and_wait
        monkeypatch.setattr(
            orchestrator, "_dispatch_and_wait", lambda wid, phase, ctx: "Bad output"
        )

        # Mock validation to return RETRY
        monkeypatch.setattr(
            orchestrator, "_validate_output", lambda w, p, o: "RETRY"
        )

        workflow = orchestrator._execute_phase(workflow, WorkflowPhase.REVIEW)

        # Should still be in REVIEWING state with retry count incremented
        assert workflow.state == WorkflowState.REVIEWING
        assert workflow.current_phase_retries == 1


class TestOrchestratorCompoundDecision:
    """Tests for compound phase decision making."""

    def test_decide_compound_yes(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test compound decision returns True."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Add user authentication")
        workflow.state = WorkflowState.WORK_COMPLETE
        workflow.work_output = "Implemented JWT authentication with refresh tokens"

        mock_result = MagicMock()
        mock_result.stdout = "YES - this is a reusable pattern"
        mock_result.returncode = 0

        with patch("subprocess.run", return_value=mock_result):
            should_compound = orchestrator.decide_compound(workflow)

        assert should_compound is True

    def test_decide_compound_no(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test compound decision returns False."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Fix typo in README")
        workflow.state = WorkflowState.WORK_COMPLETE
        workflow.work_output = "Fixed typo: 'teh' -> 'the'"

        mock_result = MagicMock()
        mock_result.stdout = "NO - trivial change"
        mock_result.returncode = 0

        with patch("subprocess.run", return_value=mock_result):
            should_compound = orchestrator.decide_compound(workflow)

        assert should_compound is False

    def test_decide_compound_wrong_state(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test compound decision returns False for wrong state."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.workflow_mgr.create("Test task")
        # State is PENDING, not WORK_COMPLETE

        should_compound = orchestrator.decide_compound(workflow)
        assert should_compound is False


class TestOrchestratorHelpers:
    """Tests for orchestrator helper methods."""

    def test_get_workflow_status(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test getting workflow status."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        workflow = orchestrator.submit_workflow("Test task")
        status = orchestrator.get_workflow_status(workflow.id)

        assert status["id"] == workflow.id
        assert status["state"] == "pending"

    def test_list_workflows(
        self, redis_client: RedisClient, test_config: Config, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test listing workflows."""
        orchestrator = Orchestrator(test_config)
        monkeypatch.setattr(orchestrator, "redis", redis_client)
        monkeypatch.setattr(orchestrator.workflow_mgr, "redis", redis_client)

        orchestrator.submit_workflow("Task 1")
        orchestrator.submit_workflow("Task 2")

        workflows = orchestrator.list_workflows()
        assert len(workflows) == 2


class TestPhaseRoles:
    """Tests for phase role mappings."""

    def test_all_phases_have_roles(self) -> None:
        """Test all phases have assigned roles."""
        for phase in WorkflowPhase:
            assert phase in PHASE_ROLES
            assert PHASE_ROLES[phase] is not None
