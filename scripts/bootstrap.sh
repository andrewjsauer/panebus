#!/bin/bash
#
# PaneBus Bootstrap Script
#
# Creates a tmux session with admin, watchdog, and worker panes.
#
# Usage:
#   ./scripts/bootstrap.sh [NUM_WORKERS]
#
# Environment variables:
#   PANEBUS_SESSION  - tmux session name (default: panebus)
#   PANEBUS_WORKERS  - number of worker panes (default: 4)
#   PANEBUS_REDIS_URL - Redis connection URL

set -euo pipefail

# Configuration
SESSION_NAME="${PANEBUS_SESSION:-panebus}"
NUM_WORKERS="${1:-${PANEBUS_WORKERS:-4}}"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Check dependencies
check_dependencies() {
    log_info "Checking dependencies..."

    if ! command -v tmux &> /dev/null; then
        log_error "tmux not found. Please install tmux."
        exit 1
    fi

    if ! command -v redis-cli &> /dev/null; then
        log_error "redis-cli not found. Please install Redis."
        exit 1
    fi

    if ! command -v python &> /dev/null; then
        log_error "python not found. Please install Python 3.11+."
        exit 1
    fi

    # Check Redis connectivity
    if ! redis-cli ping &> /dev/null; then
        log_error "Cannot connect to Redis. Is Redis running?"
        exit 1
    fi

    log_info "All dependencies OK"
}

# Kill existing session
cleanup_existing() {
    if tmux has-session -t "$SESSION_NAME" 2>/dev/null; then
        log_warn "Killing existing session: $SESSION_NAME"
        tmux kill-session -t "$SESSION_NAME"
    fi
}

# Create the session
create_session() {
    log_info "Creating tmux session: $SESSION_NAME"

    # Create session with admin window
    tmux new-session -d -s "$SESSION_NAME" -n "control" -x 200 -y 50

    # Split for watchdog
    tmux split-window -t "$SESSION_NAME:control" -h

    # Admin in left pane
    tmux select-pane -t "$SESSION_NAME:control.0"
    tmux send-keys -t "$SESSION_NAME:control.0" "# Admin pane - run: python -m panebus.admin" Enter
    tmux send-keys -t "$SESSION_NAME:control.0" "python -m panebus.admin" Enter

    # Watchdog in right pane
    tmux select-pane -t "$SESSION_NAME:control.1"
    tmux send-keys -t "$SESSION_NAME:control.1" "# Watchdog pane" Enter
    tmux send-keys -t "$SESSION_NAME:control.1" "python -m panebus.watchdog" Enter

    log_info "Created control window with admin and watchdog"
}

# Create worker panes
create_workers() {
    log_info "Creating $NUM_WORKERS worker panes..."

    # Create workers window
    tmux new-window -t "$SESSION_NAME" -n "workers"

    # Create initial panes with tiled layout
    for ((i=1; i<NUM_WORKERS; i++)); do
        tmux split-window -t "$SESSION_NAME:workers"
        tmux select-layout -t "$SESSION_NAME:workers" tiled
    done

    # Start workers in each pane
    for ((i=0; i<NUM_WORKERS; i++)); do
        tmux select-pane -t "$SESSION_NAME:workers.$i"
        tmux send-keys -t "$SESSION_NAME:workers.$i" "# Worker $i" Enter
        tmux send-keys -t "$SESSION_NAME:workers.$i" "python -m panebus.worker --role worker-$i" Enter
    done

    log_info "Started $NUM_WORKERS workers"
}

# Create a status window
create_status_window() {
    tmux new-window -t "$SESSION_NAME" -n "status"
    tmux send-keys -t "$SESSION_NAME:status" "watch -n 2 'redis-cli --no-raw SMEMBERS panes:active'" Enter
}

# Main
main() {
    echo "======================================"
    echo "  PaneBus Bootstrap"
    echo "======================================"
    echo

    check_dependencies
    cleanup_existing
    create_session
    create_workers
    create_status_window

    # Select control window
    tmux select-window -t "$SESSION_NAME:control"

    echo
    log_info "PaneBus started successfully!"
    echo
    echo "  Session: $SESSION_NAME"
    echo "  Workers: $NUM_WORKERS"
    echo
    echo "  To attach: tmux attach -t $SESSION_NAME"
    echo "  To stop:   tmux kill-session -t $SESSION_NAME"
    echo
}

main "$@"
