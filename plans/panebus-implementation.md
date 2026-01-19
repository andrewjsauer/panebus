# PaneBus: Distributed Worker Coordination System

> **Status**: Implementation Plan (Deepened)
> **Created**: 2026-01-19
> **Deepened**: 2026-01-19
> **Category**: feat: distributed-systems, tmux, redis

---

## Enhancement Summary

**Research agents used:** 9 parallel agents (Architecture, Security, Performance, Python, Simplicity, Pattern Recognition, Agent-Native, Redis Best Practices, Observability)

### Key Improvements Discovered

1. **Watchdog Leader Election** - Multiple watchdogs need coordination to avoid duplicate respawns
2. **Visibility Timeout Pattern** - Track `claimed_at` timestamp for proper stale command recovery
3. **Security Hardening** - Command injection prevention, TLS transport, proper authentication
4. **Connection Pooling** - Essential for production Redis usage under load
5. **PUBLISH Notification** - Hybrid BLMOVE + PUBLISH for sub-50ms p99 latency
6. **Graceful Degradation** - Circuit breaker pattern for Redis failures

### Critical Issues Identified

| Issue | Severity | Section |
|-------|----------|---------|
| No Watchdog leader election | High | Architecture |
| Command injection via shell type | Critical | Security |
| No TLS for Redis transport | High | Security |
| Missing visibility timeout tracking | Medium | Reliability |
| Threading safety in Worker | Medium | Python |
| No backpressure mechanism | Medium | Performance |

### Simplification Opportunities (MVP)

The simplicity review identified these can be deferred to reduce MVP scope by ~60%:
- Event streaming (use simple logging initially)
- Idempotency keys (add in Phase 2)
- Complex retry logic (simple DLQ first)
- Metrics export (defer to Phase 4)

---

## Overview

PaneBus is a distributed worker coordination system that uses **tmux as the execution surface** and **Redis as the control plane**. It enables orchestrating multiple AI agents or worker processes across tmux panes with reliable message delivery, health monitoring, and automatic recovery.

### Mental Model

```
tmux    = rack of machines (execution surface)
Redis   = backplane (control plane)
Workers = dumb executors
Admin   = router + policy engine
Watchdog = health monitor + recovery
```

### Key Invariants

1. **tmux is the execution surface** - panes are isolated worker environments
2. **Redis is the shared control plane** - all coordination via Redis, never tmux send-keys
3. **Workers coordinate by messages** - no direct pane-to-pane communication
4. **Liveness is explicit** - heartbeat TTL keys
5. **Recovery is automatic** - watchdog respawns dead panes
6. **Addressing is pane-scoped** - every worker has unique identity

---

## Problem Statement

When running multiple AI agents or worker processes, you need:

- **Reliable command dispatch** - commands must not be lost
- **Health monitoring** - detect crashed/hung workers
- **Automatic recovery** - respawn failed workers without manual intervention
- **Observability** - know what's happening across all workers
- **Separation of concerns** - agents focus on work, not coordination

The original specification uses `BLPOP` which **loses commands on worker crashes**. This plan fixes that critical flaw and adds production-hardening.

---

## Technical Approach

### Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                              REDIS                                       │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐ │
│  │ cmd:<pane>   │  │ processing:  │  │ hb:<pane>    │  │ events       │ │
│  │ (list)       │  │   <pane>     │  │ (TTL key)    │  │ (stream)     │ │
│  └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘ │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐ │
│  │ dlq          │  │ panes:active │  │ panes:meta   │  │ executed:*   │ │
│  │ (list)       │  │ (set)        │  │ (hash)       │  │ (TTL keys)   │ │
│  └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘ │
└─────────────────────────────────────────────────────────────────────────┘
         │                    │                    │
    ┌────▼────┐          ┌────▼────┐          ┌────▼────┐
    │  Admin  │          │Watchdog │          │ Worker  │
    │         │          │         │          │  (N)    │
    │ • Route │          │ • Check │          │ • BLMOVE│
    │ • Policy│          │   hb:*  │          │ • Exec  │
    │ • DLQ   │          │ • Respawn│         │ • ACK   │
    │ • Metrics│         │ • Quarantine│      │ • HB    │
    └─────────┘          └─────────┘          └─────────┘
```

### Critical Fix: Reliable Queue Pattern

**Problem**: `BLPOP` removes commands from the queue atomically. If a worker crashes after `BLPOP` but before completing the command, **the command is lost forever**.

**Solution**: Use `BLMOVE` (Redis 6.2+) to atomically move commands to an in-progress list:

```python
# Instead of:
# command = redis.blpop(f"cmd:{pane_id}", timeout=1)  # LOSSY!

# Use:
command = redis.blmove(
    f"cmd:{pane_id}",           # source queue
    f"processing:{pane_id}",    # in-progress list
    timeout=1,
    wherefrom="RIGHT",
    whereto="LEFT"
)

# After successful execution:
redis.lrem(f"processing:{pane_id}", 1, command)

# Recovery: Watchdog moves stale processing items back to queue
```

**Why this works**: The command exists in `processing:{pane_id}` until explicitly removed. If worker crashes, the recovery process can return it to the queue.

### Research Insights: Reliable Queue Pattern

**Best Practices (from Redis research):**
- Use **visibility timeout** pattern: Store `claimed_at` timestamp with each processing item
- Consider **Redis Streams** as alternative: Built-in consumer groups, XREADGROUP, XACK, XCLAIM
- Set BLMOVE timeout to **5 seconds** (not 1s) to reduce Redis round-trips under low load

**Performance Optimization (from Performance agent):**
- Add **PUBLISH notification** alongside LPUSH for sub-50ms p99 latency:
  ```python
  # Admin dispatch with notification
  pipe = redis.pipeline()
  pipe.lpush(f"cmd:{pane_id}", command_json)
  pipe.publish(f"notify:{pane_id}", "1")
  pipe.execute()

  # Worker can use SUBSCRIBE for instant wake, fall back to BLMOVE
  ```
- This hybrid approach eliminates polling latency while maintaining reliability

**Alternative: Redis Streams (from Pattern agent):**
```python
# Dispatch
redis.xadd(f"stream:{pane_id}", {"command": json.dumps(cmd)})

# Worker receive (with consumer group)
messages = redis.xreadgroup(
    groupname="workers",
    consumername=pane_id,
    streams={f"stream:{pane_id}": ">"},
    count=1,
    block=5000
)

# Acknowledge after processing
redis.xack(f"stream:{pane_id}", "workers", message_id)

# Recovery: XCLAIM for pending messages
```

**Recommendation:** Start with BLMOVE (simpler, sufficient for MVP). Add Streams migration path for v2 if consumer groups or message replay needed.

### Implementation Phases

#### Phase 1: Foundation (MVP)

| Task | Description | Files |
|------|-------------|-------|
| Project scaffolding | Python package structure, dependencies | `pyproject.toml`, `src/panebus/` |
| Redis client wrapper | Connection pooling, error handling, retry | `src/panebus/redis_client.py` |
| Command schema | JSON Schema validation, types | `src/panebus/schema.py` |
| Worker component | Reliable queue, heartbeat, execution | `src/panebus/worker.py` |
| Admin component | Discovery, routing, dispatch | `src/panebus/admin.py` |
| Watchdog component | Health check, respawn, quarantine | `src/panebus/watchdog.py` |
| Bootstrap script | tmux session setup | `scripts/bootstrap.sh` |
| CLI entrypoint | User-facing commands | `src/panebus/cli.py` |

#### Phase 2: Reliability

| Task | Description | Files |
|------|-------------|-------|
| DLQ with retry | Exponential backoff, max retries | `src/panebus/dlq.py` |
| Graceful shutdown | SIGTERM handling, drain | `src/panebus/worker.py` |
| Command idempotency | Deduplication via executed keys | `src/panebus/idempotency.py` |
| Command timeouts | Worker-enforced execution limits | `src/panebus/worker.py` |
| Event stream | Structured observability events | `src/panebus/events.py` |

#### Phase 3: Agent Integration

| Task | Description | Files |
|------|-------------|-------|
| Prompt command type | Agent prompt handling | `src/panebus/commands/prompt.py` |
| Reply channels | Request/response with correlation | `src/panebus/reply.py` |
| Intent routing | Agent-to-agent via Admin | `src/panebus/router.py` |

### Research Insights: Agent Integration (from Agent-Native agent)

**Missing Agent-to-Agent Communication:**

The current design routes everything through Admin, but agents often need direct coordination:

```python
# Agent intent pattern (agent emits, Admin routes)
class AgentIntent(BaseModel):
    intent: str  # "ask_worker_2_to_parse"
    target_role: str | None = None
    target_pane: str | None = None
    payload: dict

# Worker emits intent
redis.lpush("intents", intent.model_dump_json())

# Admin watches intent queue and routes
def _intent_router(self):
    while True:
        intent_json = redis.brpop("intents", timeout=1)
        if intent_json:
            intent = AgentIntent.model_validate_json(intent_json[1])
            target = self._resolve_target(intent)
            self.dispatch(target, Command(
                type="prompt",
                payload=intent.payload
            ))
```

**Agent Introspection (for debugging):**

```python
# Expose agent state via Admin
def get_agent_state(self, pane_id: str) -> dict:
    return {
        "pane_id": pane_id,
        "metadata": redis.hgetall(f"panes:meta:{pane_id}"),
        "queue_depth": redis.llen(f"cmd:{pane_id}"),
        "processing": redis.lrange(f"processing:{pane_id}", 0, -1),
        "heartbeat_age": time.time() - float(redis.get(f"hb:{pane_id}") or 0),
        "recent_events": redis.xrange("events", "-", "+", count=10)
    }
```

**Quarantine Recovery (missing from original):**

```python
# Admin: Manual unquarantine with health check
def unquarantine(self, pane_id: str, force: bool = False):
    if not force:
        # Verify worker is actually running
        target = redis.hget(f"panes:meta:{pane_id}", "target")
        result = subprocess.run(
            ["tmux", "list-panes", "-t", target, "-F", "#{pane_pid}"],
            capture_output=True
        )
        if result.returncode != 0:
            raise ValueError("Pane not running, cannot unquarantine")

    redis.srem("panes:quarantined", pane_id)
    redis.sadd("panes:active", pane_id)
    redis.hset(f"panes:meta:{pane_id}", "status", "running")
    redis.delete(f"respawns:{pane_id}")  # Clear respawn history
```

#### Phase 4: Persistence & Operations

| Task | Description | Files |
|------|-------------|-------|
| Redis persistence | AOF configuration guidance | `docs/operations.md` |
| tmux-resurrect | Session snapshot/restore | `scripts/backup.sh` |
| Metrics export | Prometheus/OpenTelemetry | `src/panebus/metrics.py` |
| Web dashboard | Optional status UI | `src/panebus/dashboard/` |

### Research Insights: Observability (from Observability agent)

**Complete Observability Stack:**

```
┌─────────────────────────────────────────────────────────────┐
│                     OBSERVABILITY                            │
├─────────────────────────────────────────────────────────────┤
│  Logs (structlog → stdout)                                  │
│  └── Format: JSON with pane_id, command_id, trace_id        │
│  └── Ship to: Loki, CloudWatch, or file                     │
├─────────────────────────────────────────────────────────────┤
│  Metrics (prometheus_client)                                │
│  └── Expose: /metrics endpoint on Admin                     │
│  └── Key metrics: commands_total, duration, queue_depth     │
├─────────────────────────────────────────────────────────────┤
│  Traces (OpenTelemetry - optional)                          │
│  └── Span: command dispatch → execution → completion        │
│  └── Propagate trace_id in command payload                  │
├─────────────────────────────────────────────────────────────┤
│  Events (Redis Streams)                                     │
│  └── Consumer: Separate metrics aggregator process          │
│  └── Retention: MAXLEN ~ 10000                              │
└─────────────────────────────────────────────────────────────┘
```

**Grafana Dashboard Panels (recommended):**

1. **Worker Health** - Heatmap of worker heartbeats
2. **Command Throughput** - Rate of commands by type and status
3. **Queue Depth** - Per-pane queue depth over time
4. **Latency Percentiles** - p50/p95/p99 command execution time
5. **Respawns** - Respawn events timeline
6. **DLQ Size** - Dead letter queue growth

**OpenTelemetry Integration:**

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

# Setup
provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("panebus")

# In Worker command loop
with tracer.start_as_current_span(
    "execute_command",
    attributes={
        "pane_id": self.pane_id,
        "command_id": cmd.id,
        "command_type": cmd.type
    }
) as span:
    try:
        result = self._execute(cmd)
        span.set_status(StatusCode.OK)
    except Exception as e:
        span.set_status(StatusCode.ERROR, str(e))
        raise
```

---

## Detailed Design

### Data Model

#### Pane Registration

```redis
# Hash per pane with metadata
HSET panes:meta:<pane_id>
    target <tmux_target>       # e.g., "panebus:0.2"
    role <role_name>           # e.g., "worker-vision"
    started_at <timestamp>
    status "running"           # running | shutting_down | quarantined

# Active pane set for discovery
SADD panes:active <pane_id>

# Quarantine set for crash-looping panes
SADD panes:quarantined <pane_id>
```

#### Heartbeat (TTL-based liveness)

```redis
# Set key with TTL - existence = alive
SET hb:<pane_id> <timestamp> EX 60

# Configuration:
# - Interval: 10 seconds
# - TTL: 60 seconds (6x multiplier)
# - Failure detection: 60-70 seconds worst case
```

### Research Insights: Heartbeat Design

**Best Practices:**
- 6x TTL multiplier is industry standard (handles transient network issues)
- Store **monotonic counter** alongside timestamp to detect zombie processes:
  ```redis
  HSET hb:<pane_id> ts <timestamp> seq <counter> pid <process_id>
  EXPIRE hb:<pane_id> 60
  ```
- Consider **lease-based heartbeats** for stronger guarantees (see Chubby/ZooKeeper patterns)

**Performance Considerations:**
- Heartbeat operations are O(1) - negligible overhead
- Use **pipelining** for heartbeat + event emission:
  ```python
  pipe = redis.pipeline()
  pipe.setex(f"hb:{pane_id}", 60, timestamp)
  pipe.xadd("events", {"event": "heartbeat", "pane_id": pane_id})
  pipe.execute()
  ```

**Edge Cases:**
- **Clock skew**: Use Redis server time (`TIME` command) if workers on different hosts
- **Network partition**: Worker continues running but can't heartbeat - add local timeout to self-terminate

#### Command Queue (Reliable)

```redis
# Dispatch (Admin)
LPUSH cmd:<pane_id> <command_json>

# Receive (Worker) - atomic move to processing
BLMOVE cmd:<pane_id> processing:<pane_id> RIGHT LEFT 1

# Complete (Worker) - remove from processing
LREM processing:<pane_id> 1 <command_json>

# Recovery (Watchdog) - return stale items to queue
# Items in processing:<pane_id> older than timeout get moved back
```

#### Command Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "required": ["id", "type", "payload"],
  "properties": {
    "id": {
      "type": "string",
      "format": "uuid",
      "description": "Unique command identifier for idempotency"
    },
    "type": {
      "type": "string",
      "enum": ["prompt", "shell", "run", "ping", "shutdown"],
      "description": "Command type determining handler"
    },
    "payload": {
      "type": "object",
      "description": "Type-specific command data"
    },
    "reply_to": {
      "type": "string",
      "description": "Optional queue for response"
    },
    "timeout_ms": {
      "type": "integer",
      "default": 300000,
      "description": "Execution timeout in milliseconds"
    },
    "trace_id": {
      "type": "string",
      "description": "Distributed tracing correlation ID"
    },
    "created_at": {
      "type": "number",
      "description": "Unix timestamp of creation"
    }
  }
}
```

#### Events Stream

```redis
# Append event (any component)
XADD events MAXLEN ~ 10000 *
    pane_id <pane_id>
    event <event_type>
    data <json>
    timestamp <ts>

# Event types:
# - worker_started
# - worker_shutdown
# - worker_stale
# - worker_respawned
# - worker_quarantined
# - command_received
# - command_started
# - command_succeeded
# - command_failed
# - command_timeout
# - heartbeat (optional, verbose)
```

#### Dead Letter Queue

```redis
# Failed command with error context
LPUSH dlq <dlq_entry_json>

# DLQ entry schema:
{
  "original_command": {...},
  "error": "TimeoutError: execution exceeded 300000ms",
  "error_type": "timeout",
  "failed_at": 1705660800,
  "pane_id": "%12",
  "retry_count": 3,
  "permanent": false
}
```

#### Idempotency Keys

```redis
# Track executed commands (1 hour TTL)
SET executed:<command_id> 1 EX 3600
```

---

### Component Specifications

#### Worker

```
┌─────────────────────────────────────────────────────┐
│                     WORKER                          │
├─────────────────────────────────────────────────────┤
│  Startup:                                           │
│  1. Get pane_id from tmux                           │
│  2. Register in Redis (panes:meta, panes:active)    │
│  3. Start heartbeat thread                          │
│  4. Start command loop                              │
├─────────────────────────────────────────────────────┤
│  Heartbeat Thread (every 10s):                      │
│  - SET hb:<pane_id> <ts> EX 60                      │
│  - On Redis failure: retry 3x, then exit            │
├─────────────────────────────────────────────────────┤
│  Command Loop:                                      │
│  1. BLMOVE cmd:<pane_id> processing:<pane_id> 1     │
│  2. Check idempotency (skip if executed)            │
│  3. Emit command_started event                      │
│  4. Execute with timeout                            │
│  5. On success:                                     │
│     - LREM processing:<pane_id>                     │
│     - SET executed:<id>                             │
│     - Emit command_succeeded                        │
│  6. On failure:                                     │
│     - LREM processing:<pane_id>                     │
│     - LPUSH dlq                                     │
│     - Emit command_failed                           │
├─────────────────────────────────────────────────────┤
│  Graceful Shutdown (SIGTERM):                       │
│  1. Set status = shutting_down                      │
│  2. Stop accepting new commands                     │
│  3. Wait for current command (max 30s)              │
│  4. SREM panes:active                               │
│  5. DEL hb:<pane_id>                                │
│  6. Emit worker_shutdown                            │
│  7. Exit 0                                          │
└─────────────────────────────────────────────────────┘
```

#### Admin

```
┌─────────────────────────────────────────────────────┐
│                      ADMIN                          │
├─────────────────────────────────────────────────────┤
│  Discovery:                                         │
│  - SMEMBERS panes:active                            │
│  - HGETALL panes:meta:<pane_id> for each           │
├─────────────────────────────────────────────────────┤
│  Dispatch:                                          │
│  - dispatch(pane_id, command)                       │
│  - broadcast(command)  # to all active              │
│  - dispatch_by_role(role, command)                  │
├─────────────────────────────────────────────────────┤
│  Policy:                                            │
│  - Rate limiting (configurable per pane)            │
│  - Queue depth limits                               │
│  - Command validation                               │
├─────────────────────────────────────────────────────┤
│  Operations:                                        │
│  - list_panes()                                     │
│  - get_queue_depth(pane_id)                         │
│  - list_dlq()                                       │
│  - replay_dlq(entry_id)                             │
│  - purge_dlq()                                      │
└─────────────────────────────────────────────────────┘
```

#### Watchdog

```
┌─────────────────────────────────────────────────────┐
│                    WATCHDOG                         │
├─────────────────────────────────────────────────────┤
│  Health Loop (every 10s):                           │
│  1. Get SMEMBERS panes:active                       │
│  2. For each pane_id:                               │
│     - Check EXISTS hb:<pane_id>                     │
│     - Check status != shutting_down                 │
│     - If missing heartbeat and not shutting down:   │
│       → Emit worker_stale                           │
│       → Check respawn count                         │
│       → If crash-looping: quarantine               │
│       → Else: tmux respawn-pane                     │
├─────────────────────────────────────────────────────┤
│  Recovery Loop (every 30s):                         │
│  1. For each processing:<pane_id> list:             │
│     - Check item age vs timeout                     │
│     - If stale: move back to cmd:<pane_id>          │
├─────────────────────────────────────────────────────┤
│  Crash Loop Protection:                             │
│  - Track respawns in sorted set with timestamp      │
│  - If 5+ respawns in 5 minutes → quarantine         │
│  - Quarantine: SADD panes:quarantined               │
│               SREM panes:active                     │
│               Emit worker_quarantined               │
│  - Manual unquarantine required                     │
└─────────────────────────────────────────────────────┘
```

### Research Insights: Watchdog Design

**Critical Issue - Leader Election (from Architecture agent):**

Multiple Watchdog instances will cause **duplicate respawns**. Solutions:

1. **Single Watchdog** (MVP): Run exactly one Watchdog process
2. **Redis-based leader election** (recommended for v2):
   ```python
   # Acquire leadership with TTL
   acquired = redis.set(
       "watchdog:leader",
       self.instance_id,
       nx=True,  # Only if not exists
       ex=30     # 30 second lease
   )

   if acquired:
       # Refresh lease in heartbeat loop
       self._run_health_checks()
   else:
       # Standby mode - monitor leader key
       time.sleep(10)
   ```
3. **Work partitioning**: Each watchdog handles subset of panes (hash-based)

**Best Practices:**
- Add **jitter** to health check interval (10s ± 2s) to prevent thundering herd
- Use **Lua script** for atomic visibility timeout check + recovery
- Implement **circuit breaker** for Redis failures (stop respawning during outage)

**Stuck Command Recovery (from Architecture agent):**

Current design doesn't track `claimed_at`. Enhanced pattern:

```python
# Worker: Store claim timestamp when moving to processing
claim_entry = json.dumps({
    "command": command_json,
    "claimed_at": time.time(),
    "pane_id": self.pane_id
})
# Store in separate hash for visibility timeout tracking
redis.hset(f"claims:{pane_id}", command_id, time.time())

# Watchdog: Check claim age
for pane_id in active_panes:
    claims = redis.hgetall(f"claims:{pane_id}")
    for cmd_id, claimed_at in claims.items():
        if time.time() - float(claimed_at) > visibility_timeout:
            # Return to queue
            redis.lmove(f"processing:{pane_id}", f"cmd:{pane_id}", "LEFT", "RIGHT")
            redis.hdel(f"claims:{pane_id}", cmd_id)
```

**Edge Cases:**
- **Split brain**: Multiple leaders due to network partition - use fencing tokens
- **Zombie respawn**: Worker comes back after respawn started - check pane existence before respawning

---

### Flows

#### Flow 1: Normal Command Execution

```
Operator         Admin              Redis              Worker
   │               │                   │                  │
   │─ dispatch ───▶│                   │                  │
   │               │─ LPUSH cmd:X ────▶│                  │
   │               │                   │◀─ BLMOVE ────────│
   │               │                   │── command ──────▶│
   │               │                   │◀─ XADD started ──│
   │               │                   │                  │── execute
   │               │                   │◀─ LREM proc:X ───│
   │               │                   │◀─ SET executed ──│
   │               │                   │◀─ XADD success ──│
   │◀── events ────│◀── XREAD ────────│                  │
```

#### Flow 2: Worker Crash and Recovery

```
Worker              Redis              Watchdog           tmux
   │                  │                   │                 │
   │── BLMOVE ───────▶│                   │                 │
   │◀── command ──────│                   │                 │
   X (crash)          │                   │                 │
                      │                   │                 │
              [hb:X expires after 60s]    │                 │
                      │                   │                 │
                      │◀── EXISTS hb:X ───│                 │
                      │── 0 (missing) ───▶│                 │
                      │◀── XADD stale ────│                 │
                      │                   │─ respawn-pane ─▶│
                      │                   │                 │
              [new worker starts]         │                 │
                      │◀── register ──────│                 │
                      │                   │                 │
              [recovery loop runs]        │                 │
                      │◀── check proc:X ──│                 │
                      │── LMOVE back ────▶│  (stale item)   │
```

#### Flow 3: Graceful Shutdown

```
Operator         Worker              Redis              Watchdog
   │               │                   │                   │
   │─ SIGTERM ────▶│                   │                   │
   │               │─ HSET status ────▶│                   │
   │               │   shutting_down   │                   │
   │               │── finish cmd ────▶│                   │
   │               │─ SREM active ────▶│                   │
   │               │─ DEL hb:X ───────▶│                   │
   │               │─ XADD shutdown ──▶│                   │
   │               X                   │                   │
   │                                   │◀── check hb ──────│
   │                                   │   (not in active) │
   │                                   │   [skip respawn]  │
```

---

## Configuration

### Environment Variables

```bash
# Redis connection
PANEBUS_REDIS_URL=redis://localhost:6379/0
PANEBUS_REDIS_PASSWORD=secret

# Timing (in seconds)
PANEBUS_HEARTBEAT_INTERVAL=10
PANEBUS_HEARTBEAT_TTL=60
PANEBUS_COMMAND_TIMEOUT=300
PANEBUS_RECOVERY_INTERVAL=30

# Crash loop protection
PANEBUS_RESPAWN_LIMIT=5
PANEBUS_RESPAWN_WINDOW=300

# Idempotency
PANEBUS_EXECUTED_TTL=3600

# Logging
PANEBUS_LOG_LEVEL=INFO
```

### Redis Requirements

- **Version**: 6.2+ (for BLMOVE)
- **Authentication**: Required for production (PANEBUS_REDIS_PASSWORD)
- **Persistence**: Optional (AOF recommended if durability needed)
- **Memory Policy**: `volatile-lru` recommended

---

## Acceptance Criteria

### Functional Requirements

- [ ] Worker registers on startup with pane_id and role
- [ ] Worker heartbeats refresh TTL key every 10 seconds
- [ ] Commands dispatched via Admin reach target workers
- [ ] Commands not lost when worker crashes mid-execution
- [ ] Failed commands go to DLQ with error context
- [ ] Watchdog respawns workers with missing heartbeats
- [ ] Crash-looping workers get quarantined after 5 respawns in 5 minutes
- [ ] Graceful shutdown allows in-flight work to complete
- [ ] Events stream captures all state transitions

### Non-Functional Requirements

- [ ] Startup to ready: < 2 seconds
- [ ] Command dispatch latency: < 50ms p99
- [ ] Heartbeat overhead: < 1% CPU per worker
- [ ] Recovery detection latency: < 70 seconds
- [ ] Redis memory: < 100MB for 100 workers with 1000 pending commands

### Research Insights: Performance (from Performance agent)

**Achieving <50ms p99 Dispatch Latency:**

BLMOVE with 1s timeout means workers poll every 1s worst case. To achieve <50ms:

```python
# Option 1: Hybrid BLMOVE + PUBLISH (Recommended)
# Admin:
pipe = redis.pipeline()
pipe.lpush(f"cmd:{pane_id}", command_json)
pipe.publish(f"notify:{pane_id}", "1")
pipe.execute()

# Worker: Use pubsub for wake, BLMOVE for reliability
def _command_loop(self):
    pubsub = self.redis.pubsub()
    pubsub.subscribe(f"notify:{self.pane_id}")

    while not self.shutdown_requested.is_set():
        # Non-blocking check for notification
        msg = pubsub.get_message(timeout=0.05)  # 50ms

        # Always try BLMOVE (reliability)
        raw = self.redis.blmove(queue, processing, 0.1, "RIGHT", "LEFT")
        if raw:
            self._process(raw)
```

**Connection Pool Sizing:**

```python
# Rule of thumb: 2-3 connections per concurrent operation
# Worker: 2 (heartbeat thread + command loop)
# Admin: 5-10 (concurrent dispatches)
# Watchdog: 3 (health + recovery + events)

pool = ConnectionPool(
    max_connections=10,
    socket_timeout=5.0,
    socket_connect_timeout=2.0,
    retry_on_timeout=True,
    health_check_interval=30
)
```

**Backpressure Mechanism:**

```python
# Admin: Check queue depth before dispatch
MAX_QUEUE_DEPTH = 100

def dispatch(self, pane_id: str, command: Command):
    depth = self.redis.llen(f"cmd:{pane_id}")
    if depth >= MAX_QUEUE_DEPTH:
        raise QueueFullError(f"Queue depth {depth} exceeds limit")
    self.redis.lpush(f"cmd:{pane_id}", command.model_dump_json())
```

**Metrics to Monitor (from Observability agent):**

```python
# Prometheus metrics
from prometheus_client import Counter, Histogram, Gauge

commands_total = Counter('panebus_commands_total', 'Total commands', ['pane_id', 'type', 'status'])
command_duration = Histogram('panebus_command_duration_seconds', 'Command execution time', ['type'])
queue_depth = Gauge('panebus_queue_depth', 'Current queue depth', ['pane_id'])
workers_active = Gauge('panebus_workers_active', 'Number of active workers')
respawns_total = Counter('panebus_respawns_total', 'Worker respawns', ['pane_id'])
```

### Quality Gates

- [ ] 90%+ test coverage on core modules
- [ ] No high/critical security findings
- [ ] Documentation for all public APIs
- [ ] Example deployment working end-to-end

---

## Dependencies & Prerequisites

### Runtime Dependencies

| Package | Version | Purpose |
|---------|---------|---------|
| Python | 3.11+ | Runtime |
| redis-py | 5.0+ | Redis client |
| pydantic | 2.0+ | Schema validation |
| click | 8.0+ | CLI framework |
| structlog | 24.0+ | Structured logging |

### Research Insights: Python Implementation (from Python agent)

**Threading Safety Issues in Worker:**

The current Worker design has potential race conditions:

```python
# ISSUE: shared state without proper synchronization
self.current_command = cmd  # Read from main thread
# ... meanwhile in SIGTERM handler:
if self.current_command is None:  # Race condition!

# FIX: Use threading.Lock or threading.Event
class Worker:
    def __init__(self):
        self._lock = threading.Lock()
        self._current_command: Command | None = None

    @property
    def current_command(self) -> Command | None:
        with self._lock:
            return self._current_command

    @current_command.setter
    def current_command(self, cmd: Command | None):
        with self._lock:
            self._current_command = cmd
```

**Connection Pooling (Critical for Production):**

```python
# DON'T: Create new connection per operation
redis = Redis(host='localhost')  # New connection each time

# DO: Use connection pool
from redis import ConnectionPool, Redis

pool = ConnectionPool(
    host='localhost',
    port=6379,
    max_connections=10,
    decode_responses=True,
    socket_timeout=5.0,
    socket_connect_timeout=2.0,
    retry_on_timeout=True
)
redis = Redis(connection_pool=pool)
```

**Pydantic Best Practices:**

```python
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
import uuid

class Command(BaseModel):
    model_config = ConfigDict(frozen=True)  # Immutable

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: Literal["prompt", "shell", "run", "ping", "shutdown"]
    payload: dict
    timeout_ms: int = Field(default=300_000, ge=1000, le=3_600_000)
    reply_to: str | None = None
    trace_id: str | None = None
    created_at: float = Field(default_factory=time.time)

    @field_validator("payload")
    @classmethod
    def validate_payload_size(cls, v):
        if len(json.dumps(v)) > 1_000_000:  # 1MB limit
            raise ValueError("Payload too large")
        return v
```

**Structured Logging Pattern (from Observability agent):**

```python
import structlog

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer()
    ],
)

log = structlog.get_logger()

# Bind context for all subsequent logs
structlog.contextvars.bind_contextvars(
    pane_id=self.pane_id,
    role=self.role
)

# Usage
log.info("command_received", command_id=cmd.id, type=cmd.type)
log.error("command_failed", command_id=cmd.id, error=str(e))
```

### Development Dependencies

| Package | Version | Purpose |
|---------|---------|---------|
| pytest | 8.0+ | Testing |
| pytest-asyncio | 0.23+ | Async test support |
| fakeredis | 2.0+ | Redis mocking |
| ruff | 0.1+ | Linting |
| mypy | 1.8+ | Type checking |

### System Requirements

- tmux 3.0+ (for modern pane management)
- Redis 6.2+ (for BLMOVE)
- Unix-like OS (Linux, macOS)

---

## Risk Analysis & Mitigation

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| Redis single point of failure | Medium | High | Document; add Sentinel support in v2 |
| tmux session killed | Low | High | tmux-resurrect backup script |
| Command queue overflow | Low | Medium | Queue depth limits in Admin |
| Watchdog crashes | Low | High | Separate process; systemd restart |
| Network partition | Low | High | Workers exit after Redis timeout |
| Security: unauthorized access | Medium | Critical | Require Redis AUTH |

### Research Insights: Security (from Security Audit)

**Critical Security Issues Identified:**

1. **Command Injection via `shell` type** (CRITICAL)
   ```python
   # VULNERABLE (from original design):
   def _handle_shell(self, cmd):
       subprocess.run(cmd.payload["command"], shell=True)  # DANGEROUS!

   # SAFE:
   def _handle_shell(self, cmd):
       # Whitelist allowed commands
       ALLOWED_COMMANDS = {"ls", "cat", "grep", "python"}
       parts = shlex.split(cmd.payload["command"])
       if parts[0] not in ALLOWED_COMMANDS:
           raise SecurityError(f"Command not allowed: {parts[0]}")
       subprocess.run(parts, shell=False)  # No shell=True
   ```

2. **No TLS for Redis transport** (HIGH)
   - Redis traffic is plaintext by default
   - Enable TLS: `redis://localhost:6379?ssl=true&ssl_cert_reqs=required`
   - Or use stunnel/spiped for encrypted tunnel

3. **Weak authentication model** (MEDIUM)
   - Redis AUTH is single password for everything
   - Consider Redis ACLs (6.0+) for per-component permissions:
     ```redis
     ACL SETUSER worker on >workerpass ~cmd:* ~processing:* ~hb:* +@read +@write -@admin
     ACL SETUSER admin on >adminpass ~* +@all
     ACL SETUSER watchdog on >watchdogpass ~* +@all
     ```

4. **Missing input validation** (MEDIUM)
   - Validate all command payloads with Pydantic strict mode
   - Set maximum payload size (1MB recommended)
   - Sanitize any user-provided strings

**Security Recommendations:**
- [ ] Implement command whitelist for shell type
- [ ] Enable Redis TLS in production
- [ ] Use Redis ACLs for least-privilege access
- [ ] Add rate limiting to Admin dispatch
- [ ] Log all commands for audit trail
- [ ] Add authentication for Admin API (if exposed)

---

## References

### Internal References

- Architecture document: `docs/research/initial-idea.txt`

### External References

- [Redis BLMOVE Documentation](https://redis.io/docs/latest/commands/blmove/)
- [Redis Streams Documentation](https://redis.io/docs/latest/develop/data-types/streams/)
- [Building Reliable Queues in Redis](https://www.svix.com/resources/redis/reliable-queue/)
- [Distributed Locks with Heartbeats](https://compileandrun.com/redis-distrubuted-locks-with-heartbeats/)
- [tmux Scripting Guide](https://github.com/tmux/tmux/wiki/Advanced-Use)
- [BullMQ Architecture](https://docs.bullmq.io/guide/architecture)
- [Sidekiq Best Practices](https://github.com/sidekiq/sidekiq/wiki/Best-Practices)

---

## MVP Pseudo-Code

### `src/panebus/worker.py`

```python
import signal
import threading
import time
import json
from panebus.redis_client import get_redis
from panebus.schema import Command, validate_command
from panebus.events import emit_event

class Worker:
    def __init__(self, pane_id: str, role: str = "worker"):
        self.pane_id = pane_id
        self.role = role
        self.redis = get_redis()
        self.shutdown_requested = threading.Event()
        self.current_command = None

    def start(self):
        """Register and start worker loops."""
        self._register()
        self._setup_signal_handlers()

        # Start heartbeat in background thread
        self.heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            daemon=True
        )
        self.heartbeat_thread.start()

        # Run command loop in main thread
        self._command_loop()

    def _register(self):
        """Register pane in Redis."""
        self.redis.hset(f"panes:meta:{self.pane_id}", mapping={
            "target": self._get_tmux_target(),
            "role": self.role,
            "started_at": time.time(),
            "status": "running"
        })
        self.redis.sadd("panes:active", self.pane_id)
        emit_event(self.redis, "worker_started", self.pane_id)

    def _heartbeat_loop(self):
        """Refresh heartbeat TTL key."""
        interval = 10  # seconds
        ttl = 60       # seconds

        while not self.shutdown_requested.is_set():
            try:
                self.redis.setex(f"hb:{self.pane_id}", ttl, time.time())
            except Exception as e:
                # Log error, will be detected by watchdog
                pass
            self.shutdown_requested.wait(interval)

    def _command_loop(self):
        """Process commands from queue."""
        queue = f"cmd:{self.pane_id}"
        processing = f"processing:{self.pane_id}"

        while not self.shutdown_requested.is_set():
            # Atomic move: queue -> processing
            raw = self.redis.blmove(queue, processing, 1, "RIGHT", "LEFT")
            if raw is None:
                continue

            try:
                cmd = validate_command(json.loads(raw))

                # Idempotency check
                if self.redis.exists(f"executed:{cmd.id}"):
                    self.redis.lrem(processing, 1, raw)
                    continue

                self.current_command = cmd
                emit_event(self.redis, "command_started", self.pane_id,
                          {"command_id": cmd.id, "type": cmd.type})

                # Execute with timeout
                result = self._execute(cmd)

                # Success path
                self.redis.lrem(processing, 1, raw)
                self.redis.setex(f"executed:{cmd.id}", 3600, "1")
                emit_event(self.redis, "command_succeeded", self.pane_id,
                          {"command_id": cmd.id})

            except Exception as e:
                # Failure path
                self.redis.lrem(processing, 1, raw)
                self._send_to_dlq(raw, str(e))
                emit_event(self.redis, "command_failed", self.pane_id,
                          {"command_id": cmd.id, "error": str(e)})
            finally:
                self.current_command = None

    def _execute(self, cmd: Command):
        """Execute command based on type."""
        handlers = {
            "shell": self._handle_shell,
            "prompt": self._handle_prompt,
            "ping": lambda c: "pong",
        }
        handler = handlers.get(cmd.type)
        if not handler:
            raise ValueError(f"Unknown command type: {cmd.type}")
        return handler(cmd)

    def _handle_sigterm(self, signum, frame):
        """Graceful shutdown on SIGTERM."""
        self.redis.hset(f"panes:meta:{self.pane_id}", "status", "shutting_down")
        self.shutdown_requested.set()

    def _graceful_shutdown(self):
        """Clean deregistration."""
        # Wait for current command (max 30s)
        for _ in range(30):
            if self.current_command is None:
                break
            time.sleep(1)

        self.redis.srem("panes:active", self.pane_id)
        self.redis.delete(f"hb:{self.pane_id}")
        emit_event(self.redis, "worker_shutdown", self.pane_id)
```

### `src/panebus/watchdog.py`

```python
import time
import subprocess
from panebus.redis_client import get_redis
from panebus.events import emit_event

class Watchdog:
    def __init__(self):
        self.redis = get_redis()
        self.respawn_limit = 5
        self.respawn_window = 300  # 5 minutes

    def run(self):
        """Main watchdog loop."""
        while True:
            self._check_health()
            self._recover_stale_commands()
            time.sleep(10)

    def _check_health(self):
        """Check all active panes for liveness."""
        active_panes = self.redis.smembers("panes:active")

        for pane_id in active_panes:
            pane_id = pane_id.decode() if isinstance(pane_id, bytes) else pane_id

            # Check heartbeat
            if not self.redis.exists(f"hb:{pane_id}"):
                # Check if gracefully shutting down
                status = self.redis.hget(f"panes:meta:{pane_id}", "status")
                if status == b"shutting_down":
                    continue

                # Worker is dead
                emit_event(self.redis, "worker_stale", pane_id)

                # Check crash loop
                if self._is_crash_looping(pane_id):
                    self._quarantine(pane_id)
                else:
                    self._respawn(pane_id)

    def _is_crash_looping(self, pane_id: str) -> bool:
        """Check if pane has respawned too many times."""
        key = f"respawns:{pane_id}"
        now = time.time()

        # Count respawns in window
        self.redis.zremrangebyscore(key, 0, now - self.respawn_window)
        count = self.redis.zcard(key)

        return count >= self.respawn_limit

    def _respawn(self, pane_id: str):
        """Respawn a dead worker pane."""
        target = self.redis.hget(f"panes:meta:{pane_id}", "target")
        if not target:
            return

        target = target.decode() if isinstance(target, bytes) else target

        # Track respawn
        self.redis.zadd(f"respawns:{pane_id}", {str(time.time()): time.time()})

        # tmux respawn
        subprocess.run([
            "tmux", "respawn-pane", "-k", "-t", target,
            "python -m panebus.worker"
        ])

        emit_event(self.redis, "worker_respawned", pane_id)

    def _quarantine(self, pane_id: str):
        """Quarantine a crash-looping pane."""
        self.redis.srem("panes:active", pane_id)
        self.redis.sadd("panes:quarantined", pane_id)
        self.redis.hset(f"panes:meta:{pane_id}", "status", "quarantined")
        emit_event(self.redis, "worker_quarantined", pane_id)

    def _recover_stale_commands(self):
        """Move stale processing items back to queue."""
        active_panes = self.redis.smembers("panes:active")
        timeout = 300  # 5 minutes

        for pane_id in active_panes:
            pane_id = pane_id.decode() if isinstance(pane_id, bytes) else pane_id
            processing_key = f"processing:{pane_id}"
            queue_key = f"cmd:{pane_id}"

            items = self.redis.lrange(processing_key, 0, -1)
            for item in items:
                # Check if item has been processing too long
                # (In production, store claimed_at in item or separate key)
                # For MVP, just move any items when worker is dead
                if not self.redis.exists(f"hb:{pane_id}"):
                    self.redis.lrem(processing_key, 1, item)
                    self.redis.rpush(queue_key, item)
```

### `scripts/bootstrap.sh`

```bash
#!/bin/bash
set -euo pipefail

SESSION_NAME="${PANEBUS_SESSION:-panebus}"
NUM_WORKERS="${PANEBUS_WORKERS:-4}"

# Check Redis
if ! redis-cli ping &>/dev/null; then
    echo "Error: Redis not available"
    exit 1
fi

# Kill existing session if exists
tmux kill-session -t "$SESSION_NAME" 2>/dev/null || true

# Create session with admin pane
tmux new-session -d -s "$SESSION_NAME" -n "admin" "python -m panebus.admin"

# Create watchdog pane
tmux split-window -t "$SESSION_NAME:admin" -h "python -m panebus.watchdog"

# Create worker window with N panes
tmux new-window -t "$SESSION_NAME" -n "workers"

for ((i=1; i<NUM_WORKERS; i++)); do
    tmux split-window -t "$SESSION_NAME:workers"
    tmux select-layout -t "$SESSION_NAME:workers" tiled
done

# Start workers in each pane
for ((i=0; i<NUM_WORKERS; i++)); do
    tmux send-keys -t "$SESSION_NAME:workers.$i" "python -m panebus.worker" Enter
done

echo "PaneBus started: tmux attach -t $SESSION_NAME"
```

---

## Simplification Recommendations (from Simplicity agent)

The simplicity review identified opportunities to reduce MVP scope by ~60% while maintaining core value:

### Remove for MVP (Add in Later Phases)

| Feature | Current Phase | Recommendation | Reason |
|---------|---------------|----------------|--------|
| Event streaming | Phase 1 | Defer to Phase 2 | Simple logging sufficient initially |
| Idempotency keys | Phase 2 | Defer to Phase 3 | BLMOVE already prevents most duplicates |
| Complex retry logic | Phase 2 | Simple DLQ only | Retry adds complexity, manual replay sufficient |
| OpenTelemetry | Phase 4 | Optional addon | Overkill for <10 workers |
| Web dashboard | Phase 4 | CLI tools first | Most users prefer terminal |

### Simplified MVP Scope

```
Phase 1 (MVP):
├── Worker: BLMOVE + heartbeat + basic execution
├── Watchdog: Health check + respawn (single instance)
├── Admin: List panes + dispatch + queue depth
├── CLI: panebus start|stop|status|dispatch
└── Bootstrap: Shell script

Phase 2 (Reliability):
├── DLQ with manual replay
├── Graceful shutdown
├── Crash loop protection
└── Structlog JSON logging

Phase 3 (Production):
├── Event streaming
├── Idempotency
├── Metrics export
└── Agent intent routing
```

### Code That Can Be Simpler

```python
# BEFORE: Over-engineered handler registry
handlers = {
    "shell": self._handle_shell,
    "prompt": self._handle_prompt,
    "ping": lambda c: "pong",
    "run": self._handle_run,
    "shutdown": self._handle_shutdown,
}

# AFTER: Just handle prompt and ping for MVP
def _execute(self, cmd: Command):
    if cmd.type == "ping":
        return "pong"
    elif cmd.type == "prompt":
        return self._handle_prompt(cmd)
    else:
        raise ValueError(f"Unknown type: {cmd.type}")
```

---

## Next Steps After Approval

1. Create project structure and `pyproject.toml`
2. Implement Redis client wrapper with connection pooling
3. Implement command schema with Pydantic
4. Implement Worker with reliable queue pattern
5. Implement Watchdog with health checking
6. Implement Admin with dispatch and discovery
7. Create bootstrap script
8. Add tests with fakeredis
9. Write operational documentation

---

## Research References

### Documentation Consulted
- Redis BLMOVE: https://redis.io/docs/latest/commands/blmove/
- Redis Streams: https://redis.io/docs/latest/develop/data-types/streams/
- Redis ACLs: https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/
- Pydantic V2: https://docs.pydantic.dev/latest/
- structlog: https://www.structlog.org/en/stable/
- OpenTelemetry Python: https://opentelemetry.io/docs/languages/python/

### Patterns Applied
- Reliable Queue (RPOPLPUSH/BLMOVE pattern)
- Visibility Timeout (from SQS/Celery)
- Leader Election (Redis SET NX)
- Circuit Breaker (for Redis failures)
- Backpressure (queue depth limits)

### Similar Systems Studied
- BullMQ (Node.js): Consumer groups, visibility timeout
- Celery (Python): Task states, worker heartbeats
- Sidekiq (Ruby): Reliable fetch, retry logic
- Temporal: Workflow-as-code, durable execution
