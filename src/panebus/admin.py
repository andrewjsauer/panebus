"""Admin component - service discovery, routing, and command dispatch."""

from __future__ import annotations

import uuid
from typing import Any

from panebus.config import Config, get_config
from panebus.logging import bind_context, get_logger
from panebus.redis_client import RedisClient
from panebus.schema import Command, CommandResponse, DLQEntry, PaneMeta

log = get_logger()


class QueueFullError(Exception):
    """Raised when a pane's command queue is full."""


class PaneNotFoundError(Exception):
    """Raised when a target pane is not found."""


class Admin:
    """Admin component for service discovery and command dispatch.

    Responsibilities:
    1. Discovery - list active panes and their metadata
    2. Dispatch - send commands to specific panes or by role
    3. Policy - rate limiting, queue depth limits
    4. Operations - DLQ management, status queries
    """

    def __init__(self, config: Config | None = None):
        self.config = config or get_config()
        self.redis = RedisClient(self.config)

        bind_context(component="admin")

    # Discovery
    def list_panes(self) -> list[PaneMeta]:
        """List all active panes with their metadata."""
        pane_ids = list(self.redis.get_active_panes())
        if not pane_ids:
            return []

        # Batch fetch all metadata in single pipeline call
        meta_batch = self.redis.get_panes_meta_batch(pane_ids)
        return [PaneMeta.from_redis(pane_id, meta) for pane_id, meta in meta_batch.items()]

    def list_quarantined(self) -> list[PaneMeta]:
        """List all quarantined panes."""
        pane_ids = list(self.redis.get_quarantined_panes())
        if not pane_ids:
            return []

        # Batch fetch all metadata in single pipeline call
        meta_batch = self.redis.get_panes_meta_batch(pane_ids)
        return [PaneMeta.from_redis(pane_id, meta) for pane_id, meta in meta_batch.items()]

    def get_pane(self, pane_id: str) -> PaneMeta | None:
        """Get metadata for a specific pane."""
        meta = self.redis.get_pane_meta(pane_id)
        if not meta:
            return None
        return PaneMeta.from_redis(pane_id, meta)

    def find_panes_by_role(self, role: str) -> list[PaneMeta]:
        """Find panes with a specific role."""
        return [p for p in self.list_panes() if p.role == role]

    # Dispatch
    def dispatch(self, pane_id: str, command: Command) -> None:
        """Dispatch a command to a specific pane.

        Raises:
            PaneNotFoundError: If pane is not active
            QueueFullError: If pane queue exceeds max depth
        """
        # Verify pane exists
        if pane_id not in self.redis.get_active_panes():
            raise PaneNotFoundError(f"Pane not found: {pane_id}")

        # Check queue depth (backpressure)
        depth = self.redis.get_queue_depth(pane_id)
        if depth >= self.config.max_queue_depth:
            raise QueueFullError(f"Queue full for {pane_id}: {depth} commands pending")

        # Push command
        self.redis.push_command(pane_id, command.to_json())

        log.info(
            "command_dispatched",
            pane_id=pane_id,
            command_id=command.id,
            type=command.type,
        )

    def dispatch_by_role(self, role: str, command: Command) -> list[str]:
        """Dispatch a command to all panes with a specific role.

        Returns:
            List of pane IDs that received the command
        """
        panes = self.find_panes_by_role(role)
        dispatched = []

        for pane in panes:
            try:
                self.dispatch(pane.pane_id, command)
                dispatched.append(pane.pane_id)
            except (PaneNotFoundError, QueueFullError) as e:
                log.warning(
                    "dispatch_skipped",
                    pane_id=pane.pane_id,
                    error=str(e),
                )

        return dispatched

    def broadcast(self, command: Command) -> list[str]:
        """Broadcast a command to all active panes.

        Returns:
            List of pane IDs that received the command
        """
        panes = self.list_panes()
        dispatched = []

        for pane in panes:
            try:
                self.dispatch(pane.pane_id, command)
                dispatched.append(pane.pane_id)
            except (PaneNotFoundError, QueueFullError) as e:
                log.warning(
                    "broadcast_skipped",
                    pane_id=pane.pane_id,
                    error=str(e),
                )

        return dispatched

    def dispatch_and_wait(
        self,
        pane_id: str,
        command: Command,
        timeout: float | None = None,
    ) -> CommandResponse | None:
        """Dispatch a command and wait for response.

        Uses the reply_to channel pattern for synchronous communication.

        Args:
            pane_id: Target pane ID
            command: Command to dispatch (will have reply_to set)
            timeout: Timeout in seconds (defaults to config.timing.command_timeout)

        Returns:
            CommandResponse if received, None if timeout

        Raises:
            PaneNotFoundError: If pane is not active
            QueueFullError: If pane queue exceeds max depth
        """
        if timeout is None:
            timeout = self.config.timing.command_timeout

        # Generate unique reply channel if not set
        if command.reply_to is None:
            reply_channel = f"reply:{uuid.uuid4()}"
            # Create new command with reply_to set
            command = Command(
                id=command.id,
                type=command.type,
                payload=command.payload,
                timeout_ms=command.timeout_ms,
                reply_to=reply_channel,
                trace_id=command.trace_id,
                created_at=command.created_at,
            )
        else:
            reply_channel = command.reply_to

        # Dispatch the command
        self.dispatch(pane_id, command)

        log.info(
            "dispatch_waiting",
            pane_id=pane_id,
            command_id=command.id,
            reply_channel=reply_channel,
        )

        # Wait for response
        response_json = self.redis.wait_for_response(reply_channel, timeout)

        if response_json is None:
            log.warning(
                "dispatch_timeout",
                pane_id=pane_id,
                command_id=command.id,
                timeout=timeout,
            )
            return None

        response = CommandResponse.from_json(response_json)

        log.info(
            "dispatch_response_received",
            pane_id=pane_id,
            command_id=command.id,
            success=response.success,
        )

        return response

    def dispatch_by_role_and_wait(
        self,
        role: str,
        command: Command,
        timeout: float | None = None,
    ) -> CommandResponse | None:
        """Dispatch to first available pane with role and wait for response.

        Args:
            role: Target role
            command: Command to dispatch
            timeout: Timeout in seconds

        Returns:
            CommandResponse if received, None if no pane or timeout
        """
        panes = self.find_panes_by_role(role)
        if not panes:
            log.warning("no_panes_with_role", role=role)
            return None

        # Pick the pane with lowest queue depth
        best_pane = min(panes, key=lambda p: self.redis.get_queue_depth(p.pane_id))

        return self.dispatch_and_wait(best_pane.pane_id, command, timeout)

    # Status
    def get_queue_depth(self, pane_id: str) -> int:
        """Get the queue depth for a pane."""
        return self.redis.get_queue_depth(pane_id)

    def get_processing(self, pane_id: str) -> list[Command]:
        """Get commands currently being processed by a pane."""
        raw_items = self.redis.get_processing(pane_id)
        return [Command.from_json(item) for item in raw_items]

    def check_health(self, pane_id: str) -> dict[str, Any]:
        """Get health status for a pane."""
        return {
            "pane_id": pane_id,
            "heartbeat_ok": self.redis.check_heartbeat(pane_id),
            "queue_depth": self.redis.get_queue_depth(pane_id),
            "processing_count": len(self.redis.get_processing(pane_id)),
            "metadata": self.redis.get_pane_meta(pane_id),
        }

    def get_system_status(self) -> dict[str, Any]:
        """Get overall system status."""
        active = self.list_panes()
        quarantined = self.list_quarantined()

        # Batch fetch queue depths for all active panes
        pane_ids = [p.pane_id for p in active]
        queue_depths = self.redis.get_queue_depths_batch(pane_ids)

        return {
            "active_panes": len(active),
            "quarantined_panes": len(quarantined),
            "dlq_size": self.redis.dlq_length(),
            "panes": [
                {
                    "pane_id": p.pane_id,
                    "role": p.role,
                    "status": p.status,
                    "queue_depth": queue_depths.get(p.pane_id, 0),
                }
                for p in active
            ],
        }

    # DLQ Operations
    def list_dlq(self, count: int = 100) -> list[DLQEntry]:
        """List entries in the dead letter queue."""
        raw_entries = self.redis.get_dlq(count)
        entries = []

        for raw in raw_entries:
            try:
                entries.append(DLQEntry.from_json(raw))
            except Exception as e:
                log.warning("dlq_parse_error", error=str(e))

        return entries

    def replay_dlq_entry(self, command_id: str) -> bool:
        """Replay a command from the DLQ.

        Finds the command in the DLQ and re-dispatches it to its original pane.

        Returns:
            True if replayed, False if not found
        """
        entries = self.list_dlq(1000)

        for entry in entries:
            if entry.original_command.id == command_id:
                pane_id = entry.pane_id

                # Check if pane is still active
                if pane_id not in self.redis.get_active_panes():
                    log.warning(
                        "replay_failed_pane_gone",
                        command_id=command_id,
                        pane_id=pane_id,
                    )
                    return False

                # Re-dispatch
                self.dispatch(pane_id, entry.original_command)
                log.info("dlq_entry_replayed", command_id=command_id)
                return True

        return False

    def purge_dlq(self) -> int:
        """Purge all entries from the DLQ.

        Returns:
            Number of entries purged
        """
        count = self.redis.dlq_length()
        self.redis.client.delete("dlq")
        log.info("dlq_purged", count=count)
        return count

    # Events
    def get_recent_events(self, count: int = 100) -> list[dict[str, Any]]:
        """Get recent events from the event stream."""
        events = self.redis.get_events(count)
        return [
            {
                "id": event_id,
                "pane_id": data.get("pane_id"),
                "event": data.get("event"),
                "data": data.get("data"),
                "timestamp": data.get("timestamp"),
            }
            for event_id, data in events
        ]


def main() -> None:
    """Main entrypoint for admin (interactive mode)."""
    admin = Admin()

    print("PaneBus Admin Console")
    print("=" * 40)
    print("\nSystem Status:")

    status = admin.get_system_status()
    print(f"  Active panes: {status['active_panes']}")
    print(f"  Quarantined:  {status['quarantined_panes']}")
    print(f"  DLQ size:     {status['dlq_size']}")

    if status["panes"]:
        print("\nPanes:")
        for pane in status["panes"]:
            print(f"  {pane['pane_id']} ({pane['role']}) - queue: {pane['queue_depth']}")


if __name__ == "__main__":
    main()
