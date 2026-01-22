"""Structured logging configuration for PaneBus."""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any

import structlog

_configured = False
_configure_lock = threading.Lock()


def configure_logging(level: str = "INFO", json_format: bool = False) -> None:
    """Configure structlog for logging output (thread-safe).

    Args:
        level: Log level (DEBUG, INFO, WARNING, ERROR)
        json_format: If True, output JSON. If False, human-readable format.
    """
    global _configured

    # Fast path - already configured
    if _configured:
        return

    # Slow path - need to configure
    with _configure_lock:
        # Double-check after acquiring lock
        if _configured:
            return

        # Set up standard logging
        logging.basicConfig(
            format="%(message)s",
            stream=sys.stdout,
            level=getattr(logging, level.upper()),
        )

        # Build processor chain
        processors: list[Any] = [
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="%H:%M:%S" if not json_format else "iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
        ]

        # Choose renderer based on format
        if json_format:
            processors.append(structlog.processors.JSONRenderer())
        else:
            processors.append(
                structlog.dev.ConsoleRenderer(
                    colors=True,
                    exception_formatter=structlog.dev.plain_traceback,
                )
            )

        # Configure structlog
        structlog.configure(
            processors=processors,
            wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.upper())),
            context_class=dict,
            logger_factory=structlog.PrintLoggerFactory(),
            cache_logger_on_first_use=True,
        )

        _configured = True


def get_logger(**initial_context: Any) -> structlog.stdlib.BoundLogger:
    """Get a logger with optional initial context."""
    configure_logging()
    logger: structlog.stdlib.BoundLogger = structlog.get_logger()
    if initial_context:
        logger = logger.bind(**initial_context)
    return logger


def bind_context(**context: Any) -> None:
    """Bind context variables for all subsequent logs in this context."""
    structlog.contextvars.bind_contextvars(**context)


def clear_context() -> None:
    """Clear all bound context variables."""
    structlog.contextvars.clear_contextvars()
