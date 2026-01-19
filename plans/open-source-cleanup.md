# Plan: PaneBus Open Source Best Practices Cleanup

**Created:** 2026-01-19
**Type:** Enhancement / Refactor
**Priority:** High

## Overview

Clean up PaneBus codebase to follow open source Python best practices for public contribution. This includes adding essential community files (LICENSE, CONTRIBUTING, CODE_OF_CONDUCT), implementing CI/CD with GitHub Actions, adding comprehensive tests, removing unused code, fixing performance issues, and improving contributor experience.

## Problem Statement / Motivation

PaneBus is ready to be open-sourced but lacks several essential elements:

1. **Legal**: No LICENSE file despite claiming MIT in pyproject.toml
2. **Community**: No CONTRIBUTING.md, CODE_OF_CONDUCT.md, or SECURITY.md
3. **Automation**: No CI/CD, pre-commit hooks, or issue templates
4. **Testing**: Missing tests for Worker, Watchdog, and CLI (only ~60% of code covered)
5. **Code Quality**: Unused code (ShellPayload, Event class), N+1 query patterns
6. **Documentation**: No CHANGELOG, API docs, or operations guide

Without these, contributors cannot:
- Legally determine usage rights (LICENSE)
- Know how to contribute (CONTRIBUTING)
- Trust the CI will catch issues (GitHub Actions)
- Feel safe in the community (CODE_OF_CONDUCT)

## Proposed Solution

Implement a comprehensive open source readiness package following 2025-2026 Python community standards.

---

## Technical Approach

### Phase 1: Essential Legal & Community Files

#### 1.1 Create LICENSE (MIT)

**File:** `LICENSE`

```text
MIT License

Copyright (c) 2024-2026 Andrew Sauer

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

#### 1.2 Create CONTRIBUTING.md

**File:** `CONTRIBUTING.md`

Key sections:
- Development setup (Python 3.11+, Redis 6.2+, tmux 3.0+)
- Install with `pip install -e ".[dev]"`
- Run tests with `pytest`
- Run linting with `ruff check . && ruff format --check .`
- Run type checking with `mypy src`
- PR process and commit message format (Conventional Commits)
- Code style (Ruff, mypy strict mode)

#### 1.3 Create CODE_OF_CONDUCT.md

**File:** `CODE_OF_CONDUCT.md`

Use Contributor Covenant v2.1 with enforcement contact.

#### 1.4 Create SECURITY.md

**File:** `SECURITY.md`

- Supported versions
- Responsible disclosure process
- Security contact

#### 1.5 Create CHANGELOG.md

**File:** `CHANGELOG.md`

Follow Keep a Changelog format:
```markdown
# Changelog

## [Unreleased]

### Added
- Initial release with Worker, Admin, Watchdog, CLI

### Security
- Fixed command injection in watchdog.py
- Added thread-safe connection pool initialization
```

---

### Phase 2: CI/CD & Automation

#### 2.1 Create GitHub Actions CI Workflow

**File:** `.github/workflows/ci.yml`

```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

jobs:
  test:
    runs-on: ubuntu-latest
    strategy:
      matrix:
        python-version: ["3.11", "3.12"]

    steps:
      - uses: actions/checkout@v5

      - name: Set up Python ${{ matrix.python-version }}
        uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.python-version }}

      - name: Install dependencies
        run: |
          pip install -e ".[dev]"

      - name: Run Ruff linter
        run: ruff check .

      - name: Run Ruff formatter check
        run: ruff format --check .

      - name: Run mypy
        run: mypy src

      - name: Run tests with coverage
        run: pytest --cov=panebus --cov-report=xml --cov-report=term-missing

      - name: Upload coverage
        uses: codecov/codecov-action@v4
        with:
          files: coverage.xml
```

#### 2.2 Create Pre-commit Configuration

**File:** `.pre-commit-config.yaml`

```yaml
repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v5.0.0
    hooks:
      - id: trailing-whitespace
      - id: end-of-file-fixer
      - id: check-yaml
      - id: check-toml
      - id: check-added-large-files
      - id: check-merge-conflict
      - id: detect-private-key

  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.9.0
    hooks:
      - id: ruff
        args: [--fix]
      - id: ruff-format
```

#### 2.3 Create Issue Templates

**File:** `.github/ISSUE_TEMPLATE/bug_report.yml`

Standard bug report with:
- Description
- Steps to reproduce
- Expected vs actual behavior
- Version info (PaneBus, Python, Redis, tmux)

**File:** `.github/ISSUE_TEMPLATE/feature_request.yml`

Standard feature request with:
- Problem statement
- Proposed solution
- Alternatives considered

#### 2.4 Create PR Template

**File:** `.github/PULL_REQUEST_TEMPLATE.md`

- Summary of changes
- Related issues
- Type of change (bug fix, feature, breaking change)
- Checklist (tests, docs, changelog)

#### 2.5 Create Dependabot Configuration

**File:** `.github/dependabot.yml`

```yaml
version: 2
updates:
  - package-ecosystem: "pip"
    directory: "/"
    schedule:
      interval: "weekly"
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
```

---

### Phase 3: Test Coverage Improvements

#### 3.1 Create test_worker.py

**File:** `tests/test_worker.py`

Test classes:
- `TestWorkerInitialization` - construction, config loading
- `TestWorkerHeartbeat` - heartbeat thread, interval, TTL
- `TestWorkerCommandLoop` - BLMOVE, command processing, ack
- `TestWorkerSignalHandling` - SIGTERM, SIGINT handling (mocked)
- `TestWorkerGracefulShutdown` - shutdown flag, thread join

Mock strategy:
- Mock `subprocess.run` for any tmux calls
- Mock `signal.signal` for signal handlers
- Use fakeredis for all Redis operations

#### 3.2 Create test_watchdog.py

**File:** `tests/test_watchdog.py`

Test classes:
- `TestWatchdogHealthCheck` - heartbeat detection, stale detection
- `TestWatchdogRespawn` - subprocess calls (mocked), event emission
- `TestWatchdogCrashLoop` - respawn counting, quarantine trigger
- `TestWatchdogRecovery` - stale command recovery
- `TestWatchdogValidation` - input validation (pane_id, role, target patterns)

Mock strategy:
- Mock `subprocess.run` for tmux respawn-pane
- Use fakeredis for all Redis operations

#### 3.3 Create test_cli.py

**File:** `tests/test_cli.py`

Use Click's `CliRunner` for testing.

Test classes:
- `TestCliStatus` - status command output
- `TestCliPanes` - list panes, filter by role
- `TestCliDispatch` - dispatch command, payload parsing, error handling
- `TestCliBroadcast` - broadcast to all panes
- `TestCliDLQ` - list, purge operations
- `TestCliEvents` - event stream output

---

### Phase 4: Code Cleanup

#### 4.1 Remove Unused Code

**schema.py changes:**

1. Remove `ShellPayload` class (lines 115-132) - never used
2. Remove `Event` class (lines 90-102) - events are dicts, not models
3. Keep `trace_id` and `reply_to` but add comment: "Reserved for future distributed tracing"

**redis_client.py changes:**

1. Remove redundant `RedisConnectionError` and `RedisTimeoutError` (if present) - base `RedisError` is sufficient

#### 4.2 Fix N+1 Query in Admin.list_panes()

**admin.py changes:**

Current (N+1):
```python
def list_panes(self) -> list[PaneMeta]:
    pane_ids = self.redis.get_active_panes()
    return [self.get_pane(pid) for pid in pane_ids]  # N Redis calls
```

Fixed (2 calls using pipeline):
```python
def list_panes(self) -> list[PaneMeta]:
    pane_ids = self.redis.get_active_panes()
    if not pane_ids:
        return []

    # Batch fetch all metadata in one pipeline
    metas = self.redis.get_panes_meta_batch(list(pane_ids))
    return [
        PaneMeta.from_redis(pid, meta)
        for pid, meta in zip(pane_ids, metas)
        if meta
    ]
```

**redis_client.py addition:**
```python
def get_panes_meta_batch(self, pane_ids: list[str]) -> list[dict[str, str]]:
    """Batch fetch metadata for multiple panes."""
    with pipeline(self._client) as pipe:
        for pane_id in pane_ids:
            pipe.hgetall(f"panes:meta:{pane_id}")
    return pipe.execute()
```

#### 4.3 Apply Same Fix to find_panes_by_role()

Similar N+1 pattern exists - fetch all metadata first, then filter by role.

---

### Phase 5: Documentation Improvements

#### 5.1 Update pyproject.toml

Add coverage configuration:
```toml
[tool.coverage.run]
source = ["src/panebus"]
branch = true

[tool.coverage.report]
fail_under = 80
show_missing = true
exclude_lines = [
    "pragma: no cover",
    "if TYPE_CHECKING:",
    "raise NotImplementedError",
]
```

Update pytest configuration:
```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = ["-ra", "-q", "--strict-markers"]
markers = [
    "slow: marks tests as slow",
    "integration: marks integration tests requiring Redis",
]
```

#### 5.2 Add py.typed Marker

**File:** `src/panebus/py.typed`

Empty file to indicate PEP 561 type hint support.

---

## Acceptance Criteria

### Functional Requirements

- [ ] LICENSE file exists with MIT text
- [ ] CONTRIBUTING.md provides complete contributor guide
- [ ] CODE_OF_CONDUCT.md uses Contributor Covenant v2.1
- [ ] SECURITY.md documents vulnerability reporting
- [ ] CHANGELOG.md tracks all changes
- [ ] GitHub Actions CI runs on every PR
- [ ] Pre-commit hooks enforce code quality locally
- [ ] Issue templates guide bug reports and feature requests
- [ ] PR template standardizes contributions

### Code Quality Requirements

- [ ] test_worker.py covers Worker class with >80% coverage
- [ ] test_watchdog.py covers Watchdog class with >80% coverage
- [ ] test_cli.py covers all CLI commands
- [ ] Overall test coverage ≥ 80%
- [ ] All tests pass with fakeredis (no real Redis required)
- [ ] N+1 query patterns fixed in Admin class
- [ ] Unused code removed or documented

### Non-Functional Requirements

- [ ] CI completes in under 5 minutes
- [ ] Documentation is clear for first-time contributors
- [ ] Pre-commit runs in under 30 seconds

---

## File Changes Summary

### New Files (12)

| File | Purpose |
|------|---------|
| `LICENSE` | MIT license text |
| `CONTRIBUTING.md` | Contributor guide |
| `CODE_OF_CONDUCT.md` | Community standards |
| `SECURITY.md` | Security policy |
| `CHANGELOG.md` | Release history |
| `.pre-commit-config.yaml` | Pre-commit hooks |
| `.github/workflows/ci.yml` | CI pipeline |
| `.github/ISSUE_TEMPLATE/bug_report.yml` | Bug report template |
| `.github/ISSUE_TEMPLATE/feature_request.yml` | Feature request template |
| `.github/PULL_REQUEST_TEMPLATE.md` | PR template |
| `.github/dependabot.yml` | Dependency updates |
| `src/panebus/py.typed` | PEP 561 marker |

### New Test Files (3)

| File | Purpose |
|------|---------|
| `tests/test_worker.py` | Worker class tests |
| `tests/test_watchdog.py` | Watchdog class tests |
| `tests/test_cli.py` | CLI command tests |

### Modified Files (4)

| File | Changes |
|------|---------|
| `src/panebus/schema.py` | Remove unused ShellPayload, Event classes |
| `src/panebus/admin.py` | Fix N+1 queries with batch fetching |
| `src/panebus/redis_client.py` | Add `get_panes_meta_batch()` method |
| `pyproject.toml` | Add coverage config, update pytest options |

---

## Dependencies & Prerequisites

- Python 3.11+ (already required)
- Redis 6.2+ (already required)
- tmux 3.0+ (already required)
- GitHub repository created
- Codecov account (optional, for coverage reporting)

---

## Risk Analysis & Mitigation

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| Breaking changes in test infrastructure | Low | Medium | Use fakeredis consistently; pin test dependencies |
| N+1 fix changes API behavior | Low | High | Keep same return types; add backwards-compat tests |
| Unused code removal breaks hidden usage | Low | Medium | Search entire codebase before removing |
| CI takes too long | Medium | Low | Use matrix for parallel testing; cache dependencies |

---

## Implementation Order

1. **Phase 1: Legal/Community** (Blocking)
   - LICENSE, CONTRIBUTING, CODE_OF_CONDUCT, SECURITY, CHANGELOG

2. **Phase 2: CI/CD** (High Priority)
   - GitHub Actions, pre-commit, templates, dependabot

3. **Phase 3: Tests** (High Priority)
   - test_worker.py, test_watchdog.py, test_cli.py

4. **Phase 4: Code Cleanup** (Medium Priority)
   - Remove unused code, fix N+1 queries

5. **Phase 5: Documentation** (Lower Priority)
   - pyproject.toml updates, py.typed marker

---

## Success Metrics

- All CI checks pass on main branch
- Test coverage ≥ 80%
- First external contribution received within 30 days
- Zero security vulnerabilities in dependencies
- README includes badges for CI status, coverage, PyPI version

---

## References

### Internal References
- `src/panebus/admin.py:41-50` - N+1 pattern in list_panes()
- `src/panebus/schema.py:115-132` - Unused ShellPayload class
- `src/panebus/watchdog.py:97-132` - Respawn logic needing tests

### External References
- [Python Packaging User Guide](https://packaging.python.org/)
- [Keep a Changelog](https://keepachangelog.com/)
- [Contributor Covenant](https://www.contributor-covenant.org/)
- [GitHub Actions Python](https://docs.github.com/en/actions/guides/building-and-testing-python)
- [Ruff Documentation](https://docs.astral.sh/ruff/)
