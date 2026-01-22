# PaneBus Redesign: Better Claude Code Orchestration

## Problem Statement

PaneBus was built to orchestrate multiple Claude Code instances via tmux + Redis, but the current UX is cumbersome:

1. **Verbose dispatch**: `panebus dispatch %1 prompt --payload '{"text": "...", "context": {...}}'`
2. **No response visibility**: Output truncated to 200 chars in events
3. **More work than direct use**: Why not just use Claude Code directly?

## Research Summary

### What Claude Code Provides Natively (2025-2026)

| Feature | Native Support | PaneBus Needed? |
|---------|---------------|-----------------|
| Multi-agent orchestration | Subagents, async agents | **Likely not** |
| Background execution | Ctrl+B, `/bashes` | **Likely not** |
| Programmatic control | Agent SDK (Python/TS) | **Not needed** |
| Output capture | `--output-format stream-json` | **Not needed** |
| Session continuity | `--resume <session_id>` | **Not needed** |
| External tools | MCP protocol | **Not needed** |

### What PaneBus Uniquely Provides

- **Visual debugging** via tmux panes (see multiple agents working)
- **Crash recovery** with watchdog respawn
- **Redis coordination** for distributed workers
- **Crash loop protection** (quarantine after 5 failures)

## Decision: Three Options

### Option A: Simplify PaneBus (Minimal Changes)

Add two commands to fix the UX pain points:

```bash
# Natural language dispatch (no JSON)
panebus ask %0 "Fix the failing tests"

# Watch agent output in real-time
panebus watch %0
```

**Pros**: Quick to implement, preserves existing infrastructure
**Cons**: Still maintaining custom orchestration layer

### Option B: Replace with Claude Code Native Features

Abandon PaneBus entirely. Use:

```bash
# Native subagents (defined in .claude/agents/)
claude --agent code-reviewer "Review auth.py"

# Background execution
# Press Ctrl+B to send to background, /bashes to list

# Programmatic control via SDK
from claude_agent_sdk import query
async for msg in query(prompt="Fix the tests"):
    print(msg)
```

**Pros**: No custom code to maintain, native support, better integration
**Cons**: Lose tmux visual debugging, no crash recovery

### Option C: Hybrid Approach (Recommended)

Keep PaneBus for **visual multi-agent debugging**, but simplify:

1. Add `panebus ask` for natural language dispatch
2. Add `panebus watch` for output streaming
3. Use native Claude Code for simple single-agent tasks
4. Use PaneBus when you need to **see** multiple agents working

## Recommended Implementation: Option C

### Phase 1: CLI Improvements (Core Pain Points)

#### 1.1 Add `panebus ask` command

```python
# cli.py
@main.command()
@click.argument('target')
@click.argument('message', nargs=-1, required=True)
@click.option('--wait/--no-wait', default=True, help='Wait for response')
@click.option('--timeout', default=300, help='Timeout in seconds')
def ask(target: str, message: tuple, wait: bool, timeout: int) -> None:
    """Send a natural language task to an agent.

    Examples:
        panebus ask %0 Fix the failing tests
        panebus ask %0 "Review auth.py for security issues"
        panebus ask @coder Run the test suite --no-wait
    """
    text = ' '.join(message)
    payload = {"text": text, "context": {"working_dir": os.getcwd()}}
    cmd = Command(type="prompt", payload=payload)

    if wait:
        # Stream output until completion
        admin.dispatch_and_stream(target, cmd, timeout)
    else:
        admin.dispatch(target, cmd)
        click.echo(f"Dispatched to {target}")
```

#### 1.2 Add `panebus watch` command

```python
@main.command()
@click.argument('target')
@click.option('--follow/--no-follow', '-f', default=True)
def watch(target: str, follow: bool) -> None:
    """Watch real-time output from an agent.

    Examples:
        panebus watch %0
        panebus watch %0 --no-follow  # Show recent output and exit
    """
    # Use Redis Streams to capture and replay output
    for line in admin.stream_output(target, follow=follow):
        click.echo(line, nl=False)
```

#### 1.3 Modify worker to stream output

```python
# worker.py - Replace subprocess.run with Popen for streaming
def _handle_prompt(self, cmd: Command) -> str:
    process = subprocess.Popen(
        claude_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=working_dir,
    )

    output_lines = []
    for line in process.stdout:
        output_lines.append(line)
        # Publish to Redis stream for watchers
        self.redis.publish_output(self.pane_id, cmd.id, line)

    process.wait()
    return ''.join(output_lines)
```

### Phase 2: Response Infrastructure

#### 2.1 Redis Streams for output

```python
# redis_client.py
def publish_output(self, pane_id: str, command_id: str, line: str) -> None:
    """Publish output line to Redis stream."""
    self.client.xadd(
        f"output:{pane_id}",
        {"command_id": command_id, "line": line},
        maxlen=10000  # Keep last 10k lines
    )

def stream_output(self, pane_id: str, follow: bool = True):
    """Stream output from a pane."""
    last_id = "0"
    while True:
        results = self.client.xread(
            {f"output:{pane_id}": last_id},
            block=1000 if follow else 0
        )
        if not results:
            if not follow:
                break
            continue
        for stream_name, messages in results:
            for msg_id, data in messages:
                last_id = msg_id
                yield data[b"line"].decode()
```

### Phase 3: Quality of Life

- `panebus ask @role` - dispatch by role instead of pane ID
- `panebus status --watch` - live updating status
- Shell completions for pane IDs
- `panebus logs %0` - view historical output

## File Changes Required

| File | Change |
|------|--------|
| `src/panebus/cli.py` | Add `ask`, `watch` commands |
| `src/panebus/worker.py` | Stream output via Popen, publish to Redis |
| `src/panebus/redis_client.py` | Add `publish_output`, `stream_output` methods |
| `src/panebus/admin.py` | Add `dispatch_and_stream` method |
| `README.md` | Update examples with new commands |

## When to Use What

| Scenario | Use |
|----------|-----|
| Single task, see output | `claude -p "task"` (native) |
| Multiple agents, visual debugging | PaneBus with tmux |
| Scripting/automation | Claude Agent SDK |
| Need crash recovery | PaneBus with watchdog |
| Simple background task | Native Ctrl+B |

## Alternative: Just Use tmux + Claude Directly

If PaneBus feels like overkill, consider this minimal approach:

```bash
# Terminal 1: Start Claude in a tmux pane
tmux new-session -s agents -n agent1
claude

# Terminal 2: Send commands via tmux
tmux send-keys -t agents:agent1 "Fix the failing tests" Enter

# Watch output directly in tmux
tmux attach -t agents
```

No Redis, no custom code. Just tmux and Claude Code.

## Acceptance Criteria

- [ ] `panebus ask %0 "task"` works without JSON
- [ ] `panebus watch %0` streams real-time output
- [ ] Output is not truncated in events
- [ ] User can see what Claude is doing while it works
- [ ] Documentation updated with new commands

## References

- [Claude Code CLI Reference](https://code.claude.com/docs/en/cli-reference)
- [Claude Code Subagents](https://code.claude.com/docs/en/sub-agents)
- [Claude Agent SDK](https://platform.claude.com/docs/en/agent-sdk/overview)
- [Agent Conductor](https://github.com/gaurav-yadav/agent-conductor) - Similar project with better UX
