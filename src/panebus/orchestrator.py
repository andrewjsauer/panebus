"""Orchestrator - coordinates multi-agent workflow execution.

The Orchestrator is the brain of the workflow system. It:
1. Receives workflow tasks from users
2. Dispatches phases to specialized workers
3. Validates outputs align with original request
4. Decides next phase or handles failures
5. Manages retry logic for failed phases
"""

from __future__ import annotations

import subprocess
import time
from typing import Any, Literal

from panebus.config import Config, get_config
from panebus.logging import bind_context, get_logger
from panebus.redis_client import RedisClient
from panebus.schema import (
    Command,
    CommandResponse,
    PhaseResult,
    Workflow,
    WorkflowPhase,
    WorkflowState,
)
from panebus.workflow import WorkflowManager

log = get_logger()


# Validation decisions
ValidationDecision = Literal["PROCEED", "RETRY", "ABORT"]


class OrchestratorError(Exception):
    """Base exception for orchestrator errors."""


class WorkerTimeoutError(OrchestratorError):
    """Raised when a worker times out."""


class WorkerNotFoundError(OrchestratorError):
    """Raised when no worker is available for a role."""


# Role assignments for workflow phases
PHASE_ROLES: dict[WorkflowPhase, str] = {
    WorkflowPhase.REVIEW: "reviewer",
    WorkflowPhase.PLAN: "planner",
    WorkflowPhase.WORK: "worker",
    WorkflowPhase.COMPOUND: "compounder",
}


class Orchestrator:
    """Coordinates multi-agent workflow execution.

    The Orchestrator runs in its own tmux pane and:
    1. Receives workflow submissions
    2. Dispatches phase commands to workers
    3. Waits for and validates responses
    4. Manages state transitions
    5. Handles failures and retries
    """

    def __init__(self, config: Config | None = None):
        self.config = config or get_config()
        self.redis = RedisClient(self.config)
        self.workflow_mgr = WorkflowManager(self.config)

        bind_context(component="orchestrator")

    def submit_workflow(
        self,
        request: str,
        working_dir: str | None = None,
        max_retries: int = 3,
    ) -> Workflow:
        """Submit a new workflow for execution.

        Creates the workflow and starts processing.

        Returns:
            The created Workflow object
        """
        workflow = self.workflow_mgr.create(
            request=request,
            working_dir=working_dir,
            max_retries=max_retries,
        )

        log.info(
            "workflow_submitted",
            workflow_id=workflow.id,
            request=request[:100],
        )

        return workflow

    def run_workflow(self, workflow_id: str) -> Workflow:
        """Run a workflow through all phases.

        Processes the workflow from its current state until done or failed.

        Returns:
            The completed Workflow object
        """
        workflow = self.workflow_mgr.get(workflow_id)

        log.info(
            "workflow_run_started",
            workflow_id=workflow_id,
            current_state=workflow.state.value,
        )

        while True:
            # Check if workflow is in terminal state
            if workflow.state in (WorkflowState.DONE, WorkflowState.FAILED):
                break

            # Get next phase
            next_phase = self.workflow_mgr.get_next_phase(workflow)
            if next_phase is None:
                # No more phases, mark done
                workflow = self.workflow_mgr.mark_done(workflow_id)
                break

            # Execute phase
            workflow = self._execute_phase(workflow, next_phase)

            # Refresh workflow state
            workflow = self.workflow_mgr.get(workflow_id)

        log.info(
            "workflow_run_completed",
            workflow_id=workflow_id,
            final_state=workflow.state.value,
        )

        return workflow

    def _execute_phase(self, workflow: Workflow, phase: WorkflowPhase) -> Workflow:
        """Execute a single workflow phase.

        1. Start the phase (state transition)
        2. Dispatch to worker
        3. Wait for response
        4. Validate output
        5. Complete phase or handle failure
        """
        workflow_id = workflow.id
        started_at = time.time()

        log.info(
            "phase_execution_started",
            workflow_id=workflow_id,
            phase=phase.value,
        )

        # Start the phase
        workflow = self.workflow_mgr.start_phase(workflow_id, phase)

        # Get context for this phase
        context = workflow.get_phase_context(phase)

        # Dispatch to worker and get response
        try:
            output = self._dispatch_and_wait(workflow_id, phase, context)
            success = True
            error = None
        except Exception as e:
            log.error(
                "phase_dispatch_failed",
                workflow_id=workflow_id,
                phase=phase.value,
                error=str(e),
            )
            output = ""
            success = False
            error = str(e)

        # Validate output if successful (skip for compound phase)
        if success and phase != WorkflowPhase.COMPOUND:
            decision = self._validate_output(workflow, phase, output)
            if decision == "RETRY":
                success = False
                error = "Validation failed: output did not align with request"
            elif decision == "ABORT":
                success = False
                error = "Validation aborted: fundamental misalignment"

        # Record phase result
        result = PhaseResult(
            phase=phase,
            success=success,
            output=output,
            error=error,
            started_at=started_at,
            completed_at=time.time(),
            retry_count=workflow.current_phase_retries,
        )

        workflow = self.workflow_mgr.complete_phase(workflow_id, phase, result)

        log.info(
            "phase_execution_completed",
            workflow_id=workflow_id,
            phase=phase.value,
            success=success,
        )

        return workflow

    def _dispatch_and_wait(
        self,
        workflow_id: str,
        phase: WorkflowPhase,
        context: dict[str, Any],
    ) -> str:
        """Dispatch a phase command to a worker and wait for response.

        Uses the reply_to channel pattern for synchronous communication.
        """
        role = PHASE_ROLES[phase]
        skill = self.workflow_mgr.get_skill_for_phase(phase)

        # Find a worker with the right role
        pane_id = self._find_worker(role)
        if pane_id is None:
            raise WorkerNotFoundError(f"No {role} worker available")

        # Create reply channel
        reply_channel = f"reply:{workflow_id}:{phase.value}"

        # Create workflow command
        cmd = Command(
            type="workflow",
            payload={
                "workflow_id": workflow_id,
                "phase": phase.value,
                "skill": skill,
                "context": context,
            },
            reply_to=reply_channel,
            timeout_ms=self.config.timing.command_timeout * 1000,
        )

        # Dispatch command
        self.redis.push_command(pane_id, cmd.to_json())

        log.info(
            "phase_dispatched",
            workflow_id=workflow_id,
            phase=phase.value,
            pane_id=pane_id,
            command_id=cmd.id,
        )

        # Wait for response
        timeout = self.config.timing.command_timeout
        response_json = self.redis.wait_for_response(reply_channel, timeout)

        if response_json is None:
            raise WorkerTimeoutError(
                f"Worker {pane_id} timed out after {timeout}s for phase {phase.value}"
            )

        # Parse response
        response = CommandResponse.from_json(response_json)

        if not response.success:
            raise OrchestratorError(f"Worker returned error: {response.error}")

        return response.output

    def _find_worker(self, role: str) -> str | None:
        """Find an available worker with the specified role.

        Returns the pane_id of a worker or None if none available.
        """
        active_panes = self.redis.get_active_panes()

        for pane_id in active_panes:
            meta = self.redis.get_pane_meta(pane_id)
            if meta.get("role") == role:
                # Check queue depth for load balancing
                depth = self.redis.get_queue_depth(pane_id)
                if depth < self.config.max_queue_depth:
                    return pane_id

        return None

    def _validate_output(
        self,
        workflow: Workflow,
        phase: WorkflowPhase,
        output: str,
    ) -> ValidationDecision:
        """Validate phase output aligns with original request.

        Uses Claude to semantically evaluate whether the output
        is appropriate for the original request.

        Returns: PROCEED, RETRY, or ABORT
        """
        # Build validation prompt
        prompt = self._build_validation_prompt(workflow, phase, output)

        # Call Claude for validation
        try:
            decision = self._call_claude_for_validation(prompt)
            log.info(
                "validation_completed",
                workflow_id=workflow.id,
                phase=phase.value,
                decision=decision,
            )
            return decision
        except Exception as e:
            log.warning(
                "validation_failed",
                workflow_id=workflow.id,
                phase=phase.value,
                error=str(e),
            )
            # On validation error, assume PROCEED to avoid blocking
            return "PROCEED"

    def _build_validation_prompt(
        self,
        workflow: Workflow,
        phase: WorkflowPhase,
        output: str,
    ) -> str:
        """Build the validation prompt for Claude."""
        phase_descriptions = {
            WorkflowPhase.REVIEW: "code review and analysis",
            WorkflowPhase.PLAN: "implementation plan",
            WorkflowPhase.WORK: "implementation work",
        }

        truncated_output = output[:3000] if len(output) > 3000 else output

        return f"""You are validating workflow phase output for alignment.

Original Request:
{workflow.original_request}

Phase: {phase.value} ({phase_descriptions.get(phase, "unknown")})

Phase Output:
{truncated_output}

Does this {phase.value} output align with and address the original request?

Consider:
1. Is the output relevant to the request?
2. Does it make progress toward fulfilling the request?
3. Are there any fundamental misunderstandings?

Respond with exactly one word:
- PROCEED: Output aligns well, continue to next phase
- RETRY: Output has issues but could be improved with retry
- ABORT: Fundamental misalignment, workflow should fail

Your response (one word only):"""

    def _call_claude_for_validation(self, prompt: str) -> ValidationDecision:
        """Call Claude CLI for validation decision."""
        claude_args = [
            "claude",
            "--dangerously-skip-permissions",
            "-p",
            prompt,
        ]

        result = subprocess.run(
            claude_args,
            capture_output=True,
            text=True,
            timeout=60,  # Validation should be quick
        )

        output = result.stdout.strip().upper()

        # Parse the decision
        if "PROCEED" in output:
            return "PROCEED"
        elif "RETRY" in output:
            return "RETRY"
        elif "ABORT" in output:
            return "ABORT"
        else:
            # Default to PROCEED if unclear
            log.warning("validation_unclear", output=output[:100])
            return "PROCEED"

    def decide_compound(self, workflow: Workflow) -> bool:
        """Decide whether to run the compound phase.

        Evaluates whether the work produced valuable learnings
        worth documenting.

        Returns True if compound phase should run.
        """
        if workflow.state != WorkflowState.WORK_COMPLETE:
            return False

        # Build decision prompt
        prompt = f"""You are deciding whether work should be documented.

Original Request:
{workflow.original_request}

Work Output Summary:
{(workflow.work_output or "")[:2000]}

Should this work be documented for future reference?

Consider:
1. Did it solve a novel problem?
2. Are there reusable patterns?
3. Would future developers benefit from this documentation?

Respond with exactly: YES or NO"""

        try:
            result = subprocess.run(
                ["claude", "--dangerously-skip-permissions", "-p", prompt],
                capture_output=True,
                text=True,
                timeout=60,
            )
            return "YES" in result.stdout.strip().upper()
        except Exception as e:
            log.warning("compound_decision_failed", error=str(e))
            return False

    # Convenience methods

    def submit_and_run(
        self,
        request: str,
        working_dir: str | None = None,
        max_retries: int = 3,
    ) -> Workflow:
        """Submit a workflow and run it to completion.

        Convenience method that combines submit_workflow and run_workflow.
        """
        workflow = self.submit_workflow(request, working_dir, max_retries)
        return self.run_workflow(workflow.id)

    def get_workflow_status(self, workflow_id: str) -> dict[str, Any]:
        """Get detailed workflow status."""
        return self.workflow_mgr.get_status(workflow_id)

    def list_workflows(self) -> list[dict[str, Any]]:
        """List all workflows with their status."""
        workflows = self.workflow_mgr.list_all()
        return [
            {
                "id": w.id,
                "state": w.state.value,
                "request": w.original_request[:50] + "..."
                if len(w.original_request) > 50
                else w.original_request,
                "created_at": w.created_at,
            }
            for w in workflows
        ]


def main() -> None:
    """Main entrypoint for orchestrator (testing)."""
    orchestrator = Orchestrator()

    print("PaneBus Orchestrator")
    print("=" * 40)

    status = orchestrator.workflow_mgr.get_system_status()
    print(f"Total workflows:  {status['total_workflows']}")
    print(f"Active workflows: {status['active_workflows']}")
    print(f"By state: {status['by_state']}")


if __name__ == "__main__":
    main()
