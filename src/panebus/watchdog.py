"""Watchdog component - monitors worker health and handles recovery."""

from __future__ import annotations

import re
import shlex
import subprocess
import time

from panebus.config import Config, get_config
from panebus.logging import bind_context, get_logger
from panebus.redis_client import RedisClient

log = get_logger()

# Valid patterns for pane_id and role to prevent injection
PANE_ID_PATTERN = re.compile(r"^%\d+$")
ROLE_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
TARGET_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]+:[a-zA-Z0-9_.-]+(\.\d+)?$")


class Watchdog:
    """Monitors worker health and handles automatic recovery.

    Responsibilities:
    1. Health check loop - detect missing heartbeats
    2. Recovery loop - requeue stale processing items
    3. Crash loop protection - quarantine misbehaving workers
    """

    def __init__(self, config: Config | None = None):
        self.config = config or get_config()
        self.redis = RedisClient(self.config)

        bind_context(component="watchdog")

    def run(self) -> None:
        """Main watchdog loop."""
        log.info("watchdog_starting")

        # Check Redis connectivity
        if not self.redis.ping():
            log.error("redis_not_available")
            raise RuntimeError("Redis not available")

        health_interval = self.config.timing.heartbeat_interval
        recovery_interval = self.config.timing.recovery_interval
        last_recovery = 0.0

        while True:
            try:
                # Health check (every heartbeat interval)
                self._check_health()

                # Recovery check (less frequent)
                now = time.time()
                if now - last_recovery >= recovery_interval:
                    self._recover_stale_commands()
                    last_recovery = now

                time.sleep(health_interval)

            except KeyboardInterrupt:
                log.info("watchdog_interrupted")
                break
            except Exception as e:
                log.error("watchdog_error", error=str(e))
                time.sleep(5)  # Back off on errors

    def _check_health(self) -> None:
        """Check all active panes for liveness."""
        active_panes = self.redis.get_active_panes()
        log.debug("health_check", pane_count=len(active_panes))

        for pane_id in active_panes:
            self._check_pane_health(pane_id)

    def _check_pane_health(self, pane_id: str) -> None:
        """Check health of a single pane."""
        # Check heartbeat
        if self.redis.check_heartbeat(pane_id):
            return  # Healthy

        # Check if gracefully shutting down
        meta = self.redis.get_pane_meta(pane_id)
        status = meta.get("status", "running")

        if status == "shutting_down":
            log.debug("pane_shutting_down", pane_id=pane_id)
            return

        # Worker is stale
        log.warning("pane_stale", pane_id=pane_id)
        self.redis.emit_event("worker_stale", pane_id)

        # Check for crash loop
        if self.redis.is_crash_looping(pane_id):
            log.warning("pane_crash_looping", pane_id=pane_id)
            self._quarantine(pane_id)
        else:
            self._respawn(pane_id)

    def _validate_pane_id(self, pane_id: str) -> bool:
        """Validate pane_id format to prevent injection."""
        return bool(PANE_ID_PATTERN.match(pane_id))

    def _validate_role(self, role: str) -> bool:
        """Validate role format to prevent injection."""
        return bool(ROLE_PATTERN.match(role)) and len(role) <= 64

    def _validate_target(self, target: str) -> bool:
        """Validate tmux target format to prevent injection."""
        return bool(TARGET_PATTERN.match(target)) and len(target) <= 128

    def _respawn(self, pane_id: str) -> None:
        """Respawn a dead worker pane."""
        # Validate pane_id
        if not self._validate_pane_id(pane_id):
            log.error("respawn_failed_invalid_pane_id", pane_id=pane_id)
            return

        meta = self.redis.get_pane_meta(pane_id)
        target = meta.get("target")

        if not target:
            log.error("respawn_failed_no_target", pane_id=pane_id)
            return

        # Validate target format to prevent injection
        if not self._validate_target(target):
            log.error("respawn_failed_invalid_target", pane_id=pane_id, target=target)
            return

        # Record respawn for crash loop detection
        self.redis.record_respawn(pane_id)

        # Get and validate role for respawn command
        role = meta.get("role", "worker")
        if not self._validate_role(role):
            log.error("respawn_failed_invalid_role", pane_id=pane_id, role=role)
            return

        # Build command safely - pass as separate arguments to avoid shell injection
        # Use shlex.quote for the shell command that tmux will execute
        worker_command = (
            f"python -m panebus.worker --pane-id {shlex.quote(pane_id)} --role {shlex.quote(role)}"
        )

        # tmux respawn with validated inputs
        try:
            subprocess.run(
                [
                    "tmux",
                    "respawn-pane",
                    "-k",
                    "-t",
                    target,
                    worker_command,
                ],
                check=True,
                capture_output=True,
            )
            log.info("pane_respawned", pane_id=pane_id, target=target)
            self.redis.emit_event("worker_respawned", pane_id)

        except subprocess.CalledProcessError as e:
            log.error(
                "respawn_failed",
                pane_id=pane_id,
                target=target,
                error=e.stderr.decode() if e.stderr else str(e),
            )

    def _quarantine(self, pane_id: str) -> None:
        """Quarantine a crash-looping pane."""
        self.redis.quarantine_pane(pane_id)
        self.redis.emit_event("worker_quarantined", pane_id)
        log.warning("pane_quarantined", pane_id=pane_id)

    def _recover_stale_commands(self) -> None:
        """Move stale processing items back to queue.

        A command is stale if it's in the processing list but:
        - The worker's heartbeat has expired
        - The command has been processing longer than timeout
        """
        active_panes = self.redis.get_active_panes()
        timeout = self.config.timing.command_timeout

        for pane_id in active_panes:
            self._recover_pane_commands(pane_id, timeout)

    def _recover_pane_commands(self, pane_id: str, timeout: int) -> None:
        """Recover stale commands for a single pane."""
        # Only recover if worker is not alive
        if self.redis.check_heartbeat(pane_id):
            return

        processing = self.redis.get_processing(pane_id)
        if not processing:
            return

        log.info(
            "recovering_commands",
            pane_id=pane_id,
            count=len(processing),
        )

        # Move all processing items back to queue
        # In production, would check claimed_at timestamp
        for item in processing:
            try:
                self.redis.client.lrem(f"processing:{pane_id}", 1, item)
                self.redis.client.rpush(f"cmd:{pane_id}", item)
                log.info("command_recovered", pane_id=pane_id)
            except Exception as e:
                log.error("command_recovery_failed", pane_id=pane_id, error=str(e))

    def unquarantine(self, pane_id: str, force: bool = False) -> bool:
        """Manually unquarantine a pane.

        Args:
            pane_id: The pane to unquarantine
            force: If True, skip health check

        Returns:
            True if successful, False otherwise
        """
        # Verify pane is actually quarantined
        quarantined = self.redis.get_quarantined_panes()
        if pane_id not in quarantined:
            log.warning("pane_not_quarantined", pane_id=pane_id)
            return False

        if not force:
            # Verify the pane process is running
            meta = self.redis.get_pane_meta(pane_id)
            target = meta.get("target")

            if target:
                # Validate target format to prevent injection
                if not self._validate_target(target):
                    log.error("unquarantine_failed_invalid_target", pane_id=pane_id, target=target)
                    return False

                try:
                    result = subprocess.run(
                        ["tmux", "list-panes", "-t", target.rsplit(".", 1)[0], "-F", "#{pane_id}"],
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode != 0:
                        log.error("pane_not_running", pane_id=pane_id)
                        return False
                except subprocess.CalledProcessError:
                    log.error("tmux_check_failed", pane_id=pane_id)
                    return False

        self.redis.unquarantine_pane(pane_id)
        log.info("pane_unquarantined", pane_id=pane_id)
        return True


def main() -> None:
    """Main entrypoint for watchdog."""
    watchdog = Watchdog()
    watchdog.run()


if __name__ == "__main__":
    main()
