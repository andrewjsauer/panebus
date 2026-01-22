"""Redis client wrapper with connection pooling and error handling."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import redis
from redis import ConnectionPool, Redis

from panebus.config import Config, get_config
from panebus.logging import get_logger

if TYPE_CHECKING:
    from redis.client import Pipeline

log = get_logger()

# Thread-safe global connection pool
_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


class RedisError(Exception):
    """Base exception for Redis errors."""


def get_pool(config: Config | None = None) -> ConnectionPool:
    """Get or create the global connection pool (thread-safe)."""
    global _pool

    # Fast path - pool exists
    if _pool is not None:
        return _pool

    # Slow path - need to create
    with _pool_lock:
        # Double-check after acquiring lock
        if _pool is not None:
            return _pool

        config = config or get_config()
        rc = config.redis

        _pool = ConnectionPool.from_url(
            rc.url,
            password=rc.password,
            max_connections=rc.max_connections,
            socket_timeout=rc.socket_timeout,
            socket_connect_timeout=rc.socket_connect_timeout,
            retry_on_timeout=rc.retry_on_timeout,
            health_check_interval=rc.health_check_interval,
            decode_responses=True,
        )
        log.info("redis_pool_created", url=rc.url.split("@")[-1])  # Hide password

    return _pool


def get_redis(config: Config | None = None) -> Redis[str]:
    """Get a Redis client from the connection pool."""
    pool = get_pool(config)
    return Redis(connection_pool=pool)  # type: ignore[return-value]


def reset_pool() -> None:
    """Reset the connection pool (for testing)."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.disconnect()
            _pool = None


@contextmanager
def pipeline(client: Redis[str]) -> Iterator[Pipeline[str]]:
    """Context manager for Redis pipeline operations."""
    pipe = client.pipeline()
    try:
        yield pipe
        pipe.execute()
    except redis.RedisError as e:
        log.error("pipeline_error", error=str(e))
        raise RedisError(f"Pipeline failed: {e}") from e


class RedisClient:
    """High-level Redis client with convenience methods for PaneBus operations."""

    def __init__(self, config: Config | None = None):
        self.config = config or get_config()
        self._client = get_redis(self.config)

    @property
    def client(self) -> Redis[str]:
        """Get the underlying Redis client."""
        return self._client

    def ping(self) -> bool:
        """Check Redis connectivity."""
        try:
            return self._client.ping()
        except redis.RedisError as e:
            log.error("ping_failed", error=str(e))
            return False

    # Pane registration
    def register_pane(self, pane_id: str, target: str, role: str, status: str = "running") -> None:
        """Register a pane in Redis."""
        now = time.time()
        with pipeline(self._client) as pipe:
            pipe.hset(
                f"panes:meta:{pane_id}",
                mapping={
                    "target": target,
                    "role": role,
                    "started_at": str(now),
                    "status": status,
                },
            )
            pipe.sadd("panes:active", pane_id)
        log.info("pane_registered", pane_id=pane_id, role=role)

    def deregister_pane(self, pane_id: str) -> None:
        """Remove a pane from active set."""
        with pipeline(self._client) as pipe:
            pipe.srem("panes:active", pane_id)
            pipe.delete(f"hb:{pane_id}")
        log.info("pane_deregistered", pane_id=pane_id)

    def get_active_panes(self) -> set[str]:
        """Get all active pane IDs."""
        return self._client.smembers("panes:active")

    def get_pane_meta(self, pane_id: str) -> dict[str, str]:
        """Get pane metadata."""
        return self._client.hgetall(f"panes:meta:{pane_id}")

    def get_panes_meta_batch(self, pane_ids: list[str]) -> dict[str, dict[str, str]]:
        """Get metadata for multiple panes in a single pipeline call."""
        if not pane_ids:
            return {}

        pipe = self._client.pipeline()
        for pane_id in pane_ids:
            pipe.hgetall(f"panes:meta:{pane_id}")
        results = pipe.execute()

        return {
            pane_id: result for pane_id, result in zip(pane_ids, results, strict=True) if result
        }

    def set_pane_status(self, pane_id: str, status: str) -> None:
        """Update pane status."""
        self._client.hset(f"panes:meta:{pane_id}", "status", status)

    # Heartbeat
    def heartbeat(self, pane_id: str) -> None:
        """Send heartbeat for a pane."""
        ttl = self.config.timing.heartbeat_ttl
        self._client.setex(f"hb:{pane_id}", ttl, str(time.time()))

    def check_heartbeat(self, pane_id: str) -> bool:
        """Check if pane has valid heartbeat."""
        return bool(self._client.exists(f"hb:{pane_id}"))

    # Command queue (reliable pattern)
    def push_command(self, pane_id: str, command_json: str) -> None:
        """Push a command to a pane's queue."""
        self._client.lpush(f"cmd:{pane_id}", command_json)
        # Optional: PUBLISH for instant wake
        self._client.publish(f"notify:{pane_id}", "1")

    def pop_command(self, pane_id: str) -> str | None:
        """Pop command using BLMOVE for reliability.

        Atomically moves command from queue to processing list.
        Returns None if timeout expires.
        """
        timeout = self.config.timing.blmove_timeout
        try:
            result = self._client.blmove(
                f"cmd:{pane_id}",
                f"processing:{pane_id}",
                timeout,
                "RIGHT",
                "LEFT",
            )
            return result  # type: ignore[return-value]
        except redis.exceptions.TimeoutError:
            return None  # Normal timeout, loop continues

    def ack_command(self, pane_id: str, command_json: str) -> None:
        """Acknowledge command completion (remove from processing)."""
        self._client.lrem(f"processing:{pane_id}", 1, command_json)

    def get_queue_depth(self, pane_id: str) -> int:
        """Get number of pending commands for a pane."""
        return self._client.llen(f"cmd:{pane_id}")

    def get_queue_depths_batch(self, pane_ids: list[str]) -> dict[str, int]:
        """Get queue depths for multiple panes in a single pipeline call."""
        if not pane_ids:
            return {}

        pipe = self._client.pipeline()
        for pane_id in pane_ids:
            pipe.llen(f"cmd:{pane_id}")
        results = pipe.execute()

        return dict(zip(pane_ids, results, strict=True))

    def get_processing(self, pane_id: str) -> list[str]:
        """Get commands currently being processed."""
        return self._client.lrange(f"processing:{pane_id}", 0, -1)

    # Idempotency
    def mark_executed(self, command_id: str) -> None:
        """Mark a command as executed."""
        ttl = self.config.executed_ttl
        self._client.setex(f"executed:{command_id}", ttl, "1")

    def is_executed(self, command_id: str) -> bool:
        """Check if command was already executed."""
        return bool(self._client.exists(f"executed:{command_id}"))

    # Dead letter queue
    def push_dlq(self, entry_json: str) -> None:
        """Push failed command to dead letter queue."""
        self._client.lpush("dlq", entry_json)

    def get_dlq(self, count: int = 100) -> list[str]:
        """Get entries from dead letter queue."""
        return self._client.lrange("dlq", 0, count - 1)

    def dlq_length(self) -> int:
        """Get dead letter queue length."""
        return self._client.llen("dlq")

    # Crash loop tracking
    def record_respawn(self, pane_id: str) -> None:
        """Record a respawn event."""
        now = time.time()
        key = f"respawns:{pane_id}"
        self._client.zadd(key, {str(now): now})
        # Trim old entries
        window = self.config.crash_loop.respawn_window
        self._client.zremrangebyscore(key, 0, now - window)

    def get_respawn_count(self, pane_id: str) -> int:
        """Get number of respawns in the crash loop window."""
        window = self.config.crash_loop.respawn_window
        now = time.time()
        key = f"respawns:{pane_id}"
        self._client.zremrangebyscore(key, 0, now - window)
        return self._client.zcard(key)

    def is_crash_looping(self, pane_id: str) -> bool:
        """Check if pane is crash looping."""
        count = self.get_respawn_count(pane_id)
        return count >= self.config.crash_loop.respawn_limit

    # Quarantine
    def quarantine_pane(self, pane_id: str) -> None:
        """Move pane to quarantine."""
        with pipeline(self._client) as pipe:
            pipe.srem("panes:active", pane_id)
            pipe.sadd("panes:quarantined", pane_id)
            pipe.hset(f"panes:meta:{pane_id}", "status", "quarantined")
        log.warning("pane_quarantined", pane_id=pane_id)

    def unquarantine_pane(self, pane_id: str) -> None:
        """Remove pane from quarantine."""
        with pipeline(self._client) as pipe:
            pipe.srem("panes:quarantined", pane_id)
            pipe.sadd("panes:active", pane_id)
            pipe.hset(f"panes:meta:{pane_id}", "status", "running")
            pipe.delete(f"respawns:{pane_id}")
        log.info("pane_unquarantined", pane_id=pane_id)

    def get_quarantined_panes(self) -> set[str]:
        """Get all quarantined pane IDs."""
        return self._client.smembers("panes:quarantined")

    # Events
    def emit_event(self, event_type: str, pane_id: str, data: dict[str, Any] | None = None) -> None:
        """Emit an event to the event stream."""
        self._client.xadd(
            "events",
            {
                "pane_id": pane_id,
                "event": event_type,
                "data": json.dumps(data or {}),
                "timestamp": str(time.time()),
            },
            maxlen=10000,
            approximate=True,
        )

    def get_events(
        self, count: int = 100, start: str = "-", end: str = "+"
    ) -> list[tuple[str, dict[str, str]]]:
        """Get recent events from the stream."""
        result: list[tuple[str, dict[str, str]]] = self._client.xrange(
            "events", start, end, count=count
        )
        return result

    # Workflow state management
    def save_workflow(self, workflow_id: str, workflow_json: str) -> None:
        """Save workflow state to Redis."""
        self._client.hset("workflows", workflow_id, workflow_json)
        log.debug("workflow_saved", workflow_id=workflow_id)

    def get_workflow(self, workflow_id: str) -> str | None:
        """Get workflow state from Redis."""
        return self._client.hget("workflows", workflow_id)

    def delete_workflow(self, workflow_id: str) -> None:
        """Delete a workflow from Redis."""
        self._client.hdel("workflows", workflow_id)

    def list_workflows(self) -> dict[str, str]:
        """Get all workflows."""
        return self._client.hgetall("workflows")

    def list_workflow_ids(self) -> list[str]:
        """Get all workflow IDs."""
        return list(self._client.hkeys("workflows"))

    # Response pub/sub for reply_to channels
    def publish_response(self, channel: str, response_json: str) -> None:
        """Publish a command response to a reply channel."""
        self._client.publish(channel, response_json)
        log.debug("response_published", channel=channel)

    def subscribe_response(self, channel: str) -> Any:
        """Create a pubsub subscription for a response channel."""
        pubsub = self._client.pubsub()
        pubsub.subscribe(channel)
        return pubsub

    def wait_for_response(self, channel: str, timeout: float) -> str | None:
        """Wait for a response on a channel with timeout.

        Returns the response message or None if timeout.
        """
        pubsub = self._client.pubsub()
        pubsub.subscribe(channel)

        try:
            # First message is subscription confirmation, skip it
            start_time = time.time()
            while True:
                elapsed = time.time() - start_time
                if elapsed >= timeout:
                    return None

                remaining = timeout - elapsed
                message = pubsub.get_message(timeout=min(remaining, 1.0))

                if message is None:
                    continue

                if message["type"] == "message":
                    return message["data"]  # type: ignore[no-any-return]

        finally:
            pubsub.unsubscribe(channel)
            pubsub.close()

    # Active workflow tracking
    def set_active_workflow(self, pane_id: str, workflow_id: str) -> None:
        """Set the currently active workflow for a pane."""
        self._client.hset("workflows:active", pane_id, workflow_id)

    def get_active_workflow(self, pane_id: str) -> str | None:
        """Get the currently active workflow for a pane."""
        return self._client.hget("workflows:active", pane_id)

    def clear_active_workflow(self, pane_id: str) -> None:
        """Clear the active workflow for a pane."""
        self._client.hdel("workflows:active", pane_id)

    def get_all_active_workflows(self) -> dict[str, str]:
        """Get all active workflows by pane."""
        return self._client.hgetall("workflows:active")
