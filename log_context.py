#!/usr/bin/env python3
"""Structured diagnostic logging for Avito Hunter (PL-1).

Every actual search run gets a short ``run_id``.  The scheduler, the web UI and
the collector subprocess put the same id into their log records, so one run can
be followed through the whole application log.

The format stays plain text (``docker compose logs`` friendly)::

    2026-12-05 15:00:00+0500 INFO [scheduler] [run=a81f92c1] [search=5] [source=scheduler] message

Fields are optional: messages outside a run keep the old readable shape.
"""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime

LOG_LEVEL_ENV = "AVITO_LOG_LEVEL"
DEFAULT_LEVEL = "INFO"


def new_run_id() -> str:
    """Return a short, log-friendly run identifier."""
    return secrets.token_hex(4)


def resolve_level(name: str | None = None) -> int:
    """Resolve the log level from an argument or ``AVITO_LOG_LEVEL``."""
    value = (name or os.environ.get(LOG_LEVEL_ENV) or DEFAULT_LEVEL).strip()
    level = getattr(logging, value.upper(), None)
    return level if isinstance(level, int) else logging.INFO


@dataclass(frozen=True)
class RunContext:
    """Identity of one search run shared by all components."""

    run_id: str
    search_id: int | None = None
    source: str = "scheduler"
    component: str = "scheduler"


class DiagnosticFormatter(logging.Formatter):
    """Plain-text formatter with optional component/run/search/source fields."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        local = datetime.fromtimestamp(record.created).astimezone()
        return local.strftime("%Y-%m-%d %H:%M:%S%z")

    def format(self, record: logging.LogRecord) -> str:
        parts = [self.formatTime(record), record.levelname]
        component = getattr(record, "component", None)
        if component:
            parts.append(f"[{component}]")
        run_id = getattr(record, "run_id", None)
        if run_id:
            parts.append(f"[run={run_id}]")
        search_id = getattr(record, "search_id", None)
        if search_id is not None:
            parts.append(f"[search={search_id}]")
        source = getattr(record, "source", None)
        if source:
            parts.append(f"[source={source}]")
        parts.append(record.getMessage())
        text = " ".join(parts)
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text


class ComponentFilter(logging.Filter):
    """Set a default component on records that do not carry one."""

    def __init__(self, component: str):
        super().__init__()
        self.component = component

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "component", None):
            record.component = self.component
        return True


def context_logger(
    logger: logging.Logger, context: RunContext
) -> logging.LoggerAdapter:
    """Return a logger adapter that injects the run fields."""
    return logging.LoggerAdapter(
        logger,
        {
            "run_id": context.run_id,
            "search_id": context.search_id,
            "source": context.source,
            "component": context.component,
        },
    )
