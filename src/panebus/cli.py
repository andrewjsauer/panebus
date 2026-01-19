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
def main(log_level: str) -> None:
    """PaneBus - Distributed worker coordination using tmux and Redis."""
    configure_logging(log_level)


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


if __name__ == "__main__":
    main()
