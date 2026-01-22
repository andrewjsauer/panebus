"""CLI entrypoint for PaneBus."""

from __future__ import annotations

import json
import sys

import click

from panebus import __version__
from panebus.admin import Admin
from panebus.config import get_config
from panebus.logging import configure_logging
from panebus.schema import Command


@click.group()
@click.version_option(version=__version__)
@click.option("--log-level", default="INFO", help="Log level (DEBUG, INFO, WARNING, ERROR)")
@click.option("--json-logs", is_flag=True, help="Output logs as JSON instead of human-readable")
def main(log_level: str, json_logs: bool) -> None:
    """PaneBus - Distributed worker coordination using tmux and Redis."""
    configure_logging(log_level, json_format=json_logs)


@main.command()
@click.option("--role", default="worker", help="Worker role name")
def worker(role: str) -> None:
    """Start a worker process."""
    from panebus.worker import main as worker_main

    worker_main(role=role)


@main.command()
def watchdog() -> None:
    """Start the watchdog process."""
    from panebus.watchdog import main as watchdog_main

    watchdog_main()


@main.command()
def admin() -> None:
    """Start the admin console."""
    from panebus.admin import main as admin_main

    admin_main()


@main.command()
def status() -> None:
    """Show system status."""
    admin = Admin()
    status_data = admin.get_system_status()

    click.echo("PaneBus Status")
    click.echo("=" * 40)
    click.echo(f"Active panes:     {status_data['active_panes']}")
    click.echo(f"Quarantined:      {status_data['quarantined_panes']}")
    click.echo(f"DLQ size:         {status_data['dlq_size']}")

    if status_data["panes"]:
        click.echo("\nPanes:")
        for pane in status_data["panes"]:
            click.echo(f"  {pane['pane_id']:<15} {pane['role']:<15} queue={pane['queue_depth']}")


@main.command()
def panes() -> None:
    """List all panes."""
    admin = Admin()

    click.echo("Active Panes:")
    click.echo("-" * 60)
    for pane in admin.list_panes():
        heartbeat = "✓" if admin.redis.check_heartbeat(pane.pane_id) else "✗"
        click.echo(f"  {pane.pane_id:<15} {pane.role:<15} {pane.status:<12} hb={heartbeat}")

    quarantined = admin.list_quarantined()
    if quarantined:
        click.echo("\nQuarantined Panes:")
        click.echo("-" * 60)
        for pane in quarantined:
            click.echo(f"  {pane.pane_id:<15} {pane.role:<15}")


@main.command()
@click.argument("pane_id")
@click.argument("command_type", type=click.Choice(["ping", "prompt", "shutdown"]))
@click.option("--payload", "-p", default="{}", help="JSON payload")
def dispatch(pane_id: str, command_type: str, payload: str) -> None:
    """Dispatch a command to a pane."""
    admin = Admin()

    try:
        payload_dict = json.loads(payload)
    except json.JSONDecodeError as e:
        click.echo(f"Invalid JSON payload: {e}", err=True)
        sys.exit(1)

    cmd = Command(type=command_type, payload=payload_dict)  # type: ignore[arg-type]

    try:
        admin.dispatch(pane_id, cmd)
        click.echo(f"Dispatched {command_type} to {pane_id} (id={cmd.id})")
    except Exception as e:
        click.echo(f"Dispatch failed: {e}", err=True)
        sys.exit(1)


@main.command()
@click.argument("role")
@click.argument("command_type", type=click.Choice(["ping", "prompt", "shutdown"]))
@click.option("--payload", "-p", default="{}", help="JSON payload")
def dispatch_role(role: str, command_type: str, payload: str) -> None:
    """Dispatch a command to all panes with a role."""
    admin = Admin()

    try:
        payload_dict = json.loads(payload)
    except json.JSONDecodeError as e:
        click.echo(f"Invalid JSON payload: {e}", err=True)
        sys.exit(1)

    cmd = Command(type=command_type, payload=payload_dict)  # type: ignore[arg-type]
    dispatched = admin.dispatch_by_role(role, cmd)

    click.echo(f"Dispatched to {len(dispatched)} panes: {', '.join(dispatched)}")


@main.command()
@click.argument("command_type", type=click.Choice(["ping", "prompt", "shutdown"]))
@click.option("--payload", "-p", default="{}", help="JSON payload")
def broadcast(command_type: str, payload: str) -> None:
    """Broadcast a command to all active panes."""
    admin = Admin()

    try:
        payload_dict = json.loads(payload)
    except json.JSONDecodeError as e:
        click.echo(f"Invalid JSON payload: {e}", err=True)
        sys.exit(1)

    cmd = Command(type=command_type, payload=payload_dict)  # type: ignore[arg-type]
    dispatched = admin.broadcast(cmd)

    click.echo(f"Broadcast to {len(dispatched)} panes: {', '.join(dispatched)}")


@main.command()
@click.option("--count", "-n", default=20, help="Number of entries to show")
def dlq(count: int) -> None:
    """Show dead letter queue entries."""
    admin = Admin()
    entries = admin.list_dlq(count)

    if not entries:
        click.echo("DLQ is empty")
        return

    click.echo(f"Dead Letter Queue ({len(entries)} entries):")
    click.echo("-" * 60)
    for entry in entries:
        click.echo(
            f"  {entry.original_command.id[:8]}... "
            f"type={entry.original_command.type:<8} "
            f"pane={entry.pane_id:<10} "
            f"error={entry.error_type}"
        )


@main.command()
@click.argument("command_id")
def replay(command_id: str) -> None:
    """Replay a command from the DLQ."""
    admin = Admin()

    if admin.replay_dlq_entry(command_id):
        click.echo(f"Replayed command {command_id}")
    else:
        click.echo(f"Command not found in DLQ: {command_id}", err=True)
        sys.exit(1)


@main.command()
@click.confirmation_option(prompt="Are you sure you want to purge the DLQ?")
def purge_dlq() -> None:
    """Purge all entries from the DLQ."""
    admin = Admin()
    count = admin.purge_dlq()
    click.echo(f"Purged {count} entries from DLQ")


@main.command()
@click.option("--count", "-n", default=50, help="Number of events to show")
def events(count: int) -> None:
    """Show recent events."""
    admin = Admin()
    recent = admin.get_recent_events(count)

    if not recent:
        click.echo("No events")
        return

    click.echo(f"Recent Events ({len(recent)} shown):")
    click.echo("-" * 70)
    for event in recent:
        click.echo(
            f"  {event['timestamp'][:19] if event['timestamp'] else 'unknown'} "
            f"{event['event']:<20} "
            f"pane={event['pane_id']}"
        )


@main.command()
@click.argument("pane_id")
@click.option("--force", "-f", is_flag=True, help="Force unquarantine without health check")
def unquarantine(pane_id: str, force: bool) -> None:
    """Unquarantine a pane."""
    from panebus.watchdog import Watchdog

    watchdog = Watchdog()

    if watchdog.unquarantine(pane_id, force=force):
        click.echo(f"Unquarantined {pane_id}")
    else:
        click.echo(f"Failed to unquarantine {pane_id}", err=True)
        sys.exit(1)


@main.command()
def config() -> None:
    """Show current configuration."""
    cfg = get_config()

    click.echo("PaneBus Configuration")
    click.echo("=" * 40)
    click.echo(f"Redis URL:           {cfg.redis.url.split('@')[-1]}")  # Hide password
    click.echo(f"Heartbeat interval:  {cfg.timing.heartbeat_interval}s")
    click.echo(f"Heartbeat TTL:       {cfg.timing.heartbeat_ttl}s")
    click.echo(f"Command timeout:     {cfg.timing.command_timeout}s")
    click.echo(f"Recovery interval:   {cfg.timing.recovery_interval}s")
    click.echo(f"Respawn limit:       {cfg.crash_loop.respawn_limit}")
    click.echo(f"Respawn window:      {cfg.crash_loop.respawn_window}s")
    click.echo(f"Max queue depth:     {cfg.max_queue_depth}")
    click.echo(f"Log level:           {cfg.log_level}")


# Workflow commands


@main.command("workflow")
@click.argument("request")
@click.option("--working-dir", "-d", default=None, help="Working directory for the workflow")
@click.option("--run/--no-run", default=False, help="Immediately run the workflow")
@click.option("--max-retries", default=3, help="Maximum retries per phase")
def workflow_submit(request: str, working_dir: str | None, run: bool, max_retries: int) -> None:
    """Submit a new workflow task.

    REQUEST is the task description (e.g., "Add user authentication to the API").
    """
    from panebus.orchestrator import Orchestrator

    orchestrator = Orchestrator()

    if run:
        click.echo(f"Submitting and running workflow: {request[:50]}...")
        try:
            workflow = orchestrator.submit_and_run(request, working_dir, max_retries)
            click.echo(f"Workflow completed: {workflow.id}")
            click.echo(f"Final state: {workflow.state.value}")
            if workflow.error:
                click.echo(f"Error: {workflow.error}", err=True)
        except Exception as e:
            click.echo(f"Workflow failed: {e}", err=True)
            sys.exit(1)
    else:
        workflow = orchestrator.submit_workflow(request, working_dir, max_retries)
        click.echo(f"Workflow created: {workflow.id}")
        click.echo(f"State: {workflow.state.value}")
        click.echo(f"\nRun with: panebus workflow-run {workflow.id}")


@main.command("workflow-run")
@click.argument("workflow_id")
def workflow_run(workflow_id: str) -> None:
    """Run a workflow through all phases.

    WORKFLOW_ID is the ID of a previously created workflow.
    """
    from panebus.orchestrator import Orchestrator, OrchestratorError
    from panebus.workflow import WorkflowNotFoundError

    orchestrator = Orchestrator()

    try:
        click.echo(f"Running workflow: {workflow_id}")
        workflow = orchestrator.run_workflow(workflow_id)
        click.echo(f"Workflow completed: {workflow.id}")
        click.echo(f"Final state: {workflow.state.value}")
        if workflow.error:
            click.echo(f"Error: {workflow.error}", err=True)
    except WorkflowNotFoundError:
        click.echo(f"Workflow not found: {workflow_id}", err=True)
        sys.exit(1)
    except OrchestratorError as e:
        click.echo(f"Orchestrator error: {e}", err=True)
        sys.exit(1)


@main.command("workflow-status")
@click.argument("workflow_id")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
def workflow_status(workflow_id: str, as_json: bool) -> None:
    """Show status of a workflow.

    WORKFLOW_ID is the workflow to check.
    """
    from panebus.orchestrator import Orchestrator
    from panebus.workflow import WorkflowNotFoundError

    orchestrator = Orchestrator()

    try:
        status = orchestrator.get_workflow_status(workflow_id)

        if as_json:
            click.echo(json.dumps(status, indent=2))
        else:
            click.echo(f"Workflow: {status['id']}")
            click.echo("=" * 50)
            click.echo(f"State:    {status['state']}")
            click.echo(f"Request:  {status['original_request']}")
            click.echo(f"Phases completed: {status['phase_count']}")
            click.echo(f"Review:   {'✓' if status['has_review'] else '✗'}")
            click.echo(f"Plan:     {'✓' if status['has_plan'] else '✗'}")
            click.echo(f"Work:     {'✓' if status['has_work'] else '✗'}")
            click.echo(f"Compound: {'✓' if status['has_compound'] else '✗'}")
            if status["error"]:
                click.echo(f"\nError ({status['error_phase']}): {status['error']}")

    except WorkflowNotFoundError:
        click.echo(f"Workflow not found: {workflow_id}", err=True)
        sys.exit(1)


@main.command("workflows")
@click.option("--count", "-n", default=20, help="Number of workflows to show")
@click.option("--active", is_flag=True, help="Show only active workflows")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON")
def workflows_list(count: int, active: bool, as_json: bool) -> None:
    """List workflows."""
    from panebus.workflow import WorkflowManager

    mgr = WorkflowManager()

    if active:
        all_workflows = mgr.list_active()
    else:
        all_workflows = mgr.list_all()

    # Sort by created_at descending and limit
    workflows = sorted(all_workflows, key=lambda w: w.created_at, reverse=True)[:count]

    if as_json:
        data = [
            {
                "id": w.id,
                "state": w.state.value,
                "request": w.original_request[:100],
                "created_at": w.created_at,
            }
            for w in workflows
        ]
        click.echo(json.dumps(data, indent=2))
    else:
        if not workflows:
            click.echo("No workflows found")
            return

        click.echo(f"Workflows ({len(workflows)} shown):")
        click.echo("-" * 70)
        for w in workflows:
            request_preview = w.original_request[:40]
            if len(w.original_request) > 40:
                request_preview += "..."
            click.echo(f"  {w.id[:8]}...  {w.state.value:<15} {request_preview}")


@main.command("workflow-delete")
@click.argument("workflow_id")
@click.confirmation_option(prompt="Are you sure you want to delete this workflow?")
def workflow_delete(workflow_id: str) -> None:
    """Delete a workflow."""
    from panebus.workflow import WorkflowManager, WorkflowNotFoundError

    mgr = WorkflowManager()

    try:
        mgr.get(workflow_id)  # Verify it exists
        mgr.delete(workflow_id)
        click.echo(f"Deleted workflow: {workflow_id}")
    except WorkflowNotFoundError:
        click.echo(f"Workflow not found: {workflow_id}", err=True)
        sys.exit(1)


@main.command("workflow-system-status")
def workflow_system_status() -> None:
    """Show workflow system status."""
    from panebus.workflow import WorkflowManager

    mgr = WorkflowManager()
    status = mgr.get_system_status()

    click.echo("Workflow System Status")
    click.echo("=" * 40)
    click.echo(f"Total workflows:  {status['total_workflows']}")
    click.echo(f"Active workflows: {status['active_workflows']}")

    if status["by_state"]:
        click.echo("\nBy State:")
        for state, count in sorted(status["by_state"].items()):
            click.echo(f"  {state:<20} {count}")


@main.command("orchestrator")
def orchestrator_cmd() -> None:
    """Start the orchestrator console."""
    from panebus.orchestrator import main as orchestrator_main

    orchestrator_main()


@main.command("workflow-setup")
@click.option("--session", "-s", default="panebus", help="tmux session name")
@click.option("--attach/--no-attach", default=True, help="Attach to session after setup")
def workflow_setup(session: str, attach: bool) -> None:
    """Set up tmux session with all workflow panes.

    Creates a tmux session with 5 panes:
      - Pane 0: Orchestrator
      - Pane 1: Reviewer
      - Pane 2: Planner
      - Pane 3: Worker
      - Pane 4: Compounder

    Example:
        panebus workflow-setup --session myworkflow
    """
    import shutil
    import subprocess

    # Check tmux is available
    if not shutil.which("tmux"):
        click.echo("Error: tmux not found. Please install tmux first.", err=True)
        sys.exit(1)

    # Check if session already exists
    result = subprocess.run(
        ["tmux", "has-session", "-t", session],
        capture_output=True,
    )
    if result.returncode == 0:
        click.echo(f"Session '{session}' already exists.", err=True)
        click.echo(f"Attach with: tmux attach -t {session}")
        click.echo(f"Or kill it with: tmux kill-session -t {session}")
        sys.exit(1)

    click.echo(f"Creating tmux session '{session}' with workflow panes...")

    # Get the panebus command path
    panebus_cmd = shutil.which("panebus") or "python -m panebus.cli"

    # Create session with first pane (orchestrator placeholder)
    subprocess.run(
        [
            "tmux",
            "new-session",
            "-d",
            "-s",
            session,
            "-n",
            "workflow",
        ],
        check=True,
    )

    # Split into 5 panes (2x2 grid + 1)
    # Start with horizontal split
    subprocess.run(["tmux", "split-window", "-t", f"{session}:workflow", "-h"], check=True)
    # Split left side vertically
    subprocess.run(["tmux", "split-window", "-t", f"{session}:workflow.0", "-v"], check=True)
    # Split right side vertically
    subprocess.run(["tmux", "split-window", "-t", f"{session}:workflow.2", "-v"], check=True)
    # Add 5th pane at bottom
    subprocess.run(["tmux", "split-window", "-t", f"{session}:workflow.3", "-v"], check=True)

    # Define roles for each pane
    roles = [
        ("orchestrator", "Orchestrator - coordinates workflow phases"),
        ("reviewer", "Reviewer - analyzes codebase"),
        ("planner", "Planner - creates implementation plans"),
        ("worker", "Worker - executes the plan"),
        ("compounder", "Compounder - documents learnings"),
    ]

    # Start workers in each pane
    for i, (role, description) in enumerate(roles):
        click.echo(f"  Pane {i}: {description}")
        # Send command to start worker with role
        subprocess.run(
            [
                "tmux",
                "send-keys",
                "-t",
                f"{session}:workflow.{i}",
                f"{panebus_cmd} worker --role {role}",
                "Enter",
            ],
            check=True,
        )

    # Set pane titles for easy identification
    for i, (role, _) in enumerate(roles):
        subprocess.run(
            ["tmux", "select-pane", "-t", f"{session}:workflow.{i}", "-T", role], check=True
        )

    # Enable pane titles display
    subprocess.run(["tmux", "set-option", "-t", session, "pane-border-status", "top"], check=True)
    subprocess.run(
        [
            "tmux",
            "set-option",
            "-t",
            session,
            "pane-border-format",
            " #{pane_index}: #{pane_title} ",
        ],
        check=True,
    )

    click.echo()
    click.echo(f"Workflow session '{session}' created with 5 panes.")
    click.echo()
    click.echo("Roles:")
    click.echo("  %0 - orchestrator")
    click.echo("  %1 - reviewer")
    click.echo("  %2 - planner")
    click.echo("  %3 - worker")
    click.echo("  %4 - compounder")
    click.echo()

    if attach:
        click.echo("Attaching to session...")
        subprocess.run(["tmux", "attach", "-t", session])
    else:
        click.echo(f"Attach with: tmux attach -t {session}")


@main.command("ask")
@click.argument("task", nargs=-1, required=True)
@click.option("--wait/--no-wait", default=True, help="Wait for workflow to complete")
@click.option("--timeout", default=600, help="Timeout in seconds (default: 10 min)")
@click.option("--working-dir", "-d", default=None, help="Working directory (default: current)")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed logs")
def ask(
    task: tuple[str, ...], wait: bool, timeout: int, working_dir: str | None, verbose: bool
) -> None:
    """Send a natural language task to the orchestrator.

    The orchestrator will automatically:
      1. Review the codebase
      2. Plan the implementation
      3. Execute the work
      4. Document learnings (if valuable)

    Examples:
        panebus ask Fix the failing tests
        panebus ask Add user authentication to the API
        panebus ask "Review auth.py for security issues"
        panebus ask --no-wait Refactor the payment module
    """
    import logging
    import os
    import time

    from panebus.orchestrator import Orchestrator, OrchestratorError
    from panebus.schema import WorkflowState

    # Suppress logs unless verbose mode
    if not verbose:
        logging.getLogger().setLevel(logging.WARNING)
        # Also suppress structlog output
        import structlog

        structlog.configure(
            wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING),
        )

    # Join task arguments into a single string
    task_text = " ".join(task)

    # Default to current working directory
    if working_dir is None:
        working_dir = os.getcwd()

    click.echo()
    click.echo("=" * 60)
    click.echo(f"  Task: {task_text}")
    click.echo(f"  Dir:  {working_dir}")
    click.echo("=" * 60)
    click.echo()

    orchestrator = Orchestrator()

    if wait:
        workflow = orchestrator.submit_workflow(task_text, working_dir)
        click.echo(f"Workflow started: {workflow.id[:8]}...")
        click.echo()

        # Run with progress display
        start_time = time.time()
        last_state = None
        shown_outputs = set()  # Track which phase outputs we've shown

        try:
            import threading

            result_workflow = [None]
            error_holder = [None]

            def run_workflow():
                try:
                    result_workflow[0] = orchestrator.run_workflow(workflow.id)
                except Exception as e:
                    error_holder[0] = e

            thread = threading.Thread(target=run_workflow)
            thread.start()

            # Poll for status updates and show results as they complete
            while thread.is_alive():
                elapsed = int(time.time() - start_time)
                if elapsed > timeout:
                    click.echo(f"\nTimeout after {timeout}s", err=True)
                    sys.exit(1)

                try:
                    current = orchestrator.workflow_mgr.get(workflow.id)

                    # Show state changes
                    if current.state != last_state:
                        state_name = current.state.value.replace("_", " ").title()
                        if "complete" in current.state.value.lower():
                            click.echo(f"  ✓ {state_name} ({elapsed}s)")
                        else:
                            click.echo(f"  → {state_name}...")
                        last_state = current.state

                    # Show phase outputs as they complete
                    if current.review_output and "review" not in shown_outputs:
                        shown_outputs.add("review")
                        click.echo()
                        click.echo("  ┌─ Review Findings ─────────────────────────")
                        for line in current.review_output[:800].split("\n")[:10]:
                            click.echo(f"  │ {line}")
                        if len(current.review_output) > 800:
                            click.echo("  │ ...")
                        click.echo("  └────────────────────────────────────────────")
                        click.echo()

                    if current.plan_output and "plan" not in shown_outputs:
                        shown_outputs.add("plan")
                        click.echo()
                        click.echo("  ┌─ Plan ────────────────────────────────────")
                        for line in current.plan_output[:800].split("\n")[:10]:
                            click.echo(f"  │ {line}")
                        if len(current.plan_output) > 800:
                            click.echo("  │ ...")
                        click.echo("  └────────────────────────────────────────────")
                        click.echo()

                except Exception:
                    pass

                time.sleep(2)

            thread.join()

            if error_holder[0]:
                raise error_holder[0]

            workflow = result_workflow[0] or orchestrator.workflow_mgr.get(workflow.id)

        except OrchestratorError as e:
            click.echo(f"\nOrchestrator error: {e}", err=True)
            sys.exit(1)
        except KeyboardInterrupt:
            click.echo("\nInterrupted. Workflow may still be running.")
            click.echo(f"Check status with: panebus workflow-status {workflow.id}")
            sys.exit(1)

        # Show final results
        click.echo()
        click.echo("=" * 60)
        if workflow.state == WorkflowState.DONE:
            click.echo("  ✓ WORKFLOW COMPLETE")
        else:
            click.echo(f"  ✗ WORKFLOW {workflow.state.value.upper()}")
        click.echo("=" * 60)

        if workflow.state == WorkflowState.DONE:
            # Show work output (the main result) - skip review/plan since shown above
            if workflow.work_output and "work" not in shown_outputs:
                click.echo()
                click.echo("  ┌─ Work Output ──────────────────────────────")
                for line in workflow.work_output[:1500].split("\n")[:20]:
                    click.echo(f"  │ {line}")
                if len(workflow.work_output) > 1500:
                    click.echo("  │ ...")
                click.echo("  └────────────────────────────────────────────")

            if workflow.compound_output:
                click.echo()
                click.echo("  ┌─ Documented Learnings ───────────────────")
                for line in workflow.compound_output[:500].split("\n")[:8]:
                    click.echo(f"  │ {line}")
                if len(workflow.compound_output) > 500:
                    click.echo("  │ ...")
                click.echo("  └────────────────────────────────────────────")

        elif workflow.state == WorkflowState.FAILED:
            click.echo()
            click.echo(f"  Error: {workflow.error}", err=True)
            sys.exit(1)

        click.echo()

    else:
        # Fire and forget
        workflow = orchestrator.submit_workflow(task_text, working_dir)
        click.echo(f"Workflow submitted: {workflow.id}")
        click.echo(f"Check status with: panebus workflow-status {workflow.id}")
        click.echo(f"Run with: panebus workflow-run {workflow.id}")


@main.command("workflow-teardown")
@click.argument("session", default="panebus")
@click.confirmation_option(prompt="Are you sure you want to kill this session?")
def workflow_teardown(session: str) -> None:
    """Tear down a workflow tmux session.

    Kills the tmux session and all its panes.
    """
    import subprocess

    result = subprocess.run(
        ["tmux", "kill-session", "-t", session],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        click.echo(f"Session '{session}' terminated.")
    else:
        click.echo(f"Failed to kill session: {result.stderr}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
