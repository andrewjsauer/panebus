"""Worker component - executes commands from Redis queue."""

from __future__ import annotations

import signal
import subprocess
import threading
import time
from typing import Any

from panebus.config import Config, get_config
from panebus.logging import bind_context, get_logger
from panebus.redis_client import RedisClient
from panebus.schema import Command, CommandResponse, DLQEntry, PromptPayload, WorkflowCommand

log = get_logger()


class Worker:
    """A worker that processes commands from a Redis queue.

    Uses the BLMOVE reliable queue pattern:
    1. Commands are atomically moved to a processing list
    2. On success, removed from processing list
    3. On crash, watchdog can recover and requeue
    """

    def __init__(
        self,
        pane_id: str,
        role: str = "worker",
        config: Config | None = None,
    ):
        self.pane_id = pane_id
        self.role = role
        self.config = config or get_config()
        self.redis = RedisClient(self.config)

        # Thread safety
        self._lock = threading.Lock()
        self._current_command: Command | None = None
        self._shutdown_requested = threading.Event()

        # Bind logging context
        bind_context(pane_id=pane_id, role=role, component="worker")

    @property
    def current_command(self) -> Command | None:
        """Get the currently executing command (thread-safe)."""
        with self._lock:
            return self._current_command

    @current_command.setter
    def current_command(self, cmd: Command | None) -> None:
        """Set the currently executing command (thread-safe)."""
        with self._lock:
            self._current_command = cmd

    def start(self) -> None:
        """Register and start worker loops."""
        log.info("worker_starting")

        # Get tmux target
        target = self._get_tmux_target()

        # Register in Redis
        self.redis.register_pane(self.pane_id, target, self.role)
        self.redis.emit_event("worker_started", self.pane_id, {"role": self.role})

        # Setup signal handlers
        self._setup_signal_handlers()

        # Start heartbeat thread
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            daemon=True,
            name=f"heartbeat-{self.pane_id}",
        )
        self._heartbeat_thread.start()

        # Run command loop in main thread
        try:
            self._command_loop()
        finally:
            self._graceful_shutdown()

    def _get_tmux_target(self) -> str:
        """Get the tmux target for this pane."""
        try:
            result = subprocess.run(
                ["tmux", "display-message", "-p", "#{session_name}:#{window_index}.#{pane_index}"],
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip()
        except subprocess.CalledProcessError:
            # Fallback if not in tmux
            return f"unknown:{self.pane_id}"

    def _setup_signal_handlers(self) -> None:
        """Setup handlers for graceful shutdown."""
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

    def _handle_signal(self, signum: int, frame: Any) -> None:
        """Handle shutdown signal."""
        sig_name = signal.Signals(signum).name
        log.info("shutdown_signal_received", signal=sig_name)

        # Mark as shutting down so watchdog doesn't respawn
        self.redis.set_pane_status(self.pane_id, "shutting_down")
        self._shutdown_requested.set()

    def _heartbeat_loop(self) -> None:
        """Refresh heartbeat TTL key periodically."""
        interval = self.config.timing.heartbeat_interval

        while not self._shutdown_requested.is_set():
            try:
                self.redis.heartbeat(self.pane_id)
            except Exception as e:
                log.error("heartbeat_failed", error=str(e))
                # If heartbeat fails repeatedly, exit and let watchdog respawn
                # For MVP, we just log and continue

            self._shutdown_requested.wait(interval)

    def _command_loop(self) -> None:
        """Process commands from queue using reliable BLMOVE pattern."""
        log.info("command_loop_started")

        while not self._shutdown_requested.is_set():
            # Atomic move: queue -> processing
            raw = self.redis.pop_command(self.pane_id)

            if raw is None:
                # Timeout, loop back and check shutdown
                continue

            cmd: Command | None = None
            result: Any = None
            error: str | None = None

            try:
                cmd = Command.from_json(raw)
                log.info("command_received", command_id=cmd.id, type=cmd.type)

                # Idempotency check
                if self.redis.is_executed(cmd.id):
                    log.info("command_skipped_duplicate", command_id=cmd.id)
                    self.redis.ack_command(self.pane_id, raw)
                    continue

                # Set current command (for graceful shutdown)
                self.current_command = cmd

                # Emit started event
                self.redis.emit_event(
                    "command_started",
                    self.pane_id,
                    {"command_id": cmd.id, "type": cmd.type},
                )

                # Execute with timeout
                result = self._execute(cmd)

                # Success path
                self.redis.ack_command(self.pane_id, raw)
                self.redis.mark_executed(cmd.id)
                self.redis.emit_event(
                    "command_succeeded",
                    self.pane_id,
                    {"command_id": cmd.id, "result": str(result)[:200]},
                )

                log.info("command_succeeded", command_id=cmd.id)

                # Publish response if reply_to is set
                if cmd.reply_to:
                    self._publish_response(cmd, success=True, output=str(result))

            except Exception as e:
                error = str(e)
                log.error(
                    "command_failed",
                    command_id=cmd.id if cmd is not None else "unknown",
                    error=error,
                )

                # Failure path - move to DLQ
                self.redis.ack_command(self.pane_id, raw)
                self._send_to_dlq(raw, error, type(e).__name__)

                if cmd is not None:
                    self.redis.emit_event(
                        "command_failed",
                        self.pane_id,
                        {"command_id": cmd.id, "error": error},
                    )

                    # Publish error response if reply_to is set
                    if cmd.reply_to:
                        self._publish_response(cmd, success=False, error=error)

            finally:
                self.current_command = None

    def _publish_response(
        self,
        cmd: Command,
        success: bool,
        output: str = "",
        error: str | None = None,
    ) -> None:
        """Publish command response to reply_to channel."""
        if not cmd.reply_to:
            return

        response = CommandResponse(
            command_id=cmd.id,
            success=success,
            output=output,
            error=error,
            pane_id=self.pane_id,
        )

        try:
            self.redis.publish_response(cmd.reply_to, response.to_json())
            log.debug(
                "response_published",
                command_id=cmd.id,
                reply_to=cmd.reply_to,
                success=success,
            )
        except Exception as e:
            log.error(
                "response_publish_failed",
                command_id=cmd.id,
                reply_to=cmd.reply_to,
                error=str(e),
            )

    def _execute(self, cmd: Command) -> Any:
        """Execute a command based on its type."""
        if cmd.type == "ping":
            return "pong"

        elif cmd.type == "prompt":
            return self._handle_prompt(cmd)

        elif cmd.type == "workflow":
            return self._handle_workflow(cmd)

        elif cmd.type == "shutdown":
            self._shutdown_requested.set()
            return "shutting_down"

        else:
            raise ValueError(f"Unknown command type: {cmd.type}")

    def _handle_prompt(self, cmd: Command) -> str:
        """Handle a prompt command by invoking Claude Code CLI.

        Runs claude with --dangerously-skip-permissions for autonomous execution.
        """
        payload = PromptPayload.model_validate(cmd.payload)
        log.info("prompt_received", text=payload.text[:100])

        # Build claude command
        claude_args = [
            "claude",
            "--dangerously-skip-permissions",
            "-p",  # Print mode - non-interactive
            payload.text,
        ]

        # Add working directory if specified
        working_dir = payload.context.get("working_dir") if payload.context else None

        return self._run_claude_streaming(claude_args, working_dir, "prompt")

    def _handle_workflow(self, cmd: Command) -> str:
        """Handle a workflow command by invoking a Claude skill.

        Workflow commands invoke specific skills (e.g., /workflows:review)
        and pass context from previous phases.
        """
        workflow_cmd = WorkflowCommand.model_validate(cmd.payload)
        log.info(
            "workflow_command_received",
            workflow_id=workflow_cmd.workflow_id,
            phase=workflow_cmd.phase,
            skill=workflow_cmd.skill,
        )

        # Build the prompt with context
        prompt = self._build_workflow_prompt(workflow_cmd)

        # Determine working directory
        working_dir = workflow_cmd.context.get("working_dir")

        # Invoke Claude with the skill
        return self._invoke_skill(workflow_cmd.skill, prompt, working_dir)

    def _build_workflow_prompt(self, workflow_cmd: WorkflowCommand) -> str:
        """Build a prompt for the workflow phase."""
        context = workflow_cmd.context
        original_request = context.get("original_request", "")

        # Build context section based on phase
        context_parts = [f"Original Request: {original_request}"]

        if "review_findings" in context and context["review_findings"]:
            context_parts.append(f"\nReview Findings:\n{context['review_findings'][:5000]}")

        if "plan" in context and context["plan"]:
            context_parts.append(f"\nImplementation Plan:\n{context['plan'][:5000]}")

        if "work_output" in context and context["work_output"]:
            context_parts.append(f"\nWork Output:\n{context['work_output'][:5000]}")

        context_section = "\n".join(context_parts)

        # Build the full prompt
        prompt = f"""You are executing workflow phase: {workflow_cmd.phase}
Workflow ID: {workflow_cmd.workflow_id}

Context:
{context_section}

Execute the {workflow_cmd.phase} phase for this workflow."""

        return prompt

    def _invoke_skill(self, skill: str, prompt: str, working_dir: str | None = None) -> str:
        """Invoke a Claude skill with the given prompt.

        Uses the claude CLI with the skill parameter.
        """
        log.info("invoking_skill", skill=skill, prompt_length=len(prompt))

        # Build claude command with skill
        claude_args = [
            "claude",
            "--dangerously-skip-permissions",
            "-p",
            f"{skill} {prompt}",
        ]

        return self._run_claude_streaming(claude_args, working_dir, f"skill:{skill}")

    def _run_claude_streaming(
        self,
        claude_args: list[str],
        working_dir: str | None,
        label: str,
    ) -> str:
        """Run Claude CLI with streaming output to the terminal.

        Streams output line-by-line so users can see progress in tmux panes.
        Uses a background thread to handle reading while monitoring timeout.
        """
        import sys
        import threading
        import time

        timeout = self.config.timing.command_timeout
        start_time = time.time()

        print(f"\n{'=' * 60}", flush=True)
        print(f"[{label}] Starting Claude...", flush=True)
        print(f"{'=' * 60}\n", flush=True)

        try:
            # Use script/unbuffer to force line buffering, or fall back to direct
            # Try using 'script' to create a pseudo-TTY (forces unbuffered output)
            import shutil

            if shutil.which("script"):
                # macOS/Linux: use script to create pseudo-TTY
                full_cmd = ["script", "-q", "/dev/null"] + claude_args
            else:
                full_cmd = claude_args

            process = subprocess.Popen(
                full_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                cwd=working_dir,
                bufsize=0,  # Unbuffered
            )
        except FileNotFoundError as e:
            log.error("claude_not_found", label=label)
            raise RuntimeError(
                "Claude Code CLI not found. Install with: npm install -g @anthropic-ai/claude-code"
            ) from e

        output_lines: list[str] = []
        read_complete = threading.Event()

        def reader_thread():
            """Read output in background thread."""
            try:
                for line in iter(process.stdout.readline, ""):
                    if not line:
                        break
                    output_lines.append(line)
                    # Print to terminal immediately
                    sys.stdout.write(line)
                    sys.stdout.flush()
            finally:
                read_complete.set()

        # Start reader thread
        reader = threading.Thread(target=reader_thread, daemon=True)
        reader.start()

        try:
            # Wait for process with timeout, showing heartbeat
            last_heartbeat = time.time()
            while process.poll() is None:
                elapsed = time.time() - start_time
                if elapsed > timeout:
                    process.kill()
                    log.error("claude_timeout", label=label, timeout=timeout)
                    raise subprocess.TimeoutExpired(claude_args, timeout)

                # Show heartbeat every 10 seconds if no output yet
                if time.time() - last_heartbeat > 10:
                    if not output_lines:
                        print(f"  ... still working ({int(elapsed)}s)", flush=True)
                    last_heartbeat = time.time()

                time.sleep(0.1)

            # Wait for reader to finish (with small timeout)
            reader.join(timeout=2.0)

            # Check return code
            if process.returncode != 0:
                log.warning(
                    "claude_nonzero_exit",
                    label=label,
                    returncode=process.returncode,
                )

            output = "".join(output_lines) or "No output"

            print(f"\n{'=' * 60}", flush=True)
            print(f"[{label}] Completed ({len(output)} chars)", flush=True)
            print(f"{'=' * 60}\n", flush=True)

            log.info("claude_completed", label=label, output_length=len(output))
            return output

        except Exception:
            process.kill()
            process.wait()
            raise

    def _send_to_dlq(self, raw_command: str, error: str, error_type: str) -> None:
        """Send failed command to dead letter queue."""
        try:
            cmd = Command.from_json(raw_command)
            entry = DLQEntry(
                original_command=cmd,
                error=error,
                error_type=error_type,
                pane_id=self.pane_id,
            )
            self.redis.push_dlq(entry.to_json())
        except Exception as e:
            log.error("dlq_push_failed", error=str(e))

    def _graceful_shutdown(self) -> None:
        """Clean deregistration on shutdown."""
        log.info("graceful_shutdown_starting")

        # Wait for current command (max 30s)
        for _ in range(30):
            if self.current_command is None:
                break
            time.sleep(1)

        # Deregister
        self.redis.deregister_pane(self.pane_id)
        self.redis.emit_event("worker_shutdown", self.pane_id)

        log.info("worker_shutdown_complete")


def get_pane_id() -> str:
    """Get the tmux pane ID for this process.

    Uses $TMUX_PANE environment variable which tmux sets for each pane.
    Falls back to tmux display-message if env var not set.
    """
    import os

    # Preferred: use TMUX_PANE env var (set by tmux for each pane)
    pane_id = os.environ.get("TMUX_PANE")
    if pane_id:
        return pane_id

    # Fallback: try tmux display-message (less reliable)
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "#{pane_id}"],
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError:
        pass

    # Not in tmux, generate a unique ID
    import uuid

    return f"standalone-{uuid.uuid4().hex[:8]}"


def main(role: str = "worker") -> None:
    """Main entrypoint for worker."""
    pane_id = get_pane_id()
    worker = Worker(pane_id=pane_id, role=role)
    worker.start()


if __name__ == "__main__":
    main()
