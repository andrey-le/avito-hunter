#!/usr/bin/env python3
"""Central path configuration for Avito Hunter (CP-3).

All mutable application data can live in one ``--data-dir`` / ``AVITO_DATA_DIR``
directory.  Without that option the historical project-root layout is kept.

Resolution priority:

1. explicit CLI argument (``--db``, ``--log-file``, ``--stop-file``,
   ``--collector-log-file``, ``--results-dir``, ``--diagnostics-dir``);
2. ``--data-dir`` / ``AVITO_DATA_DIR`` defaults;
3. historical project-root defaults.

The module has no imports from the application modules, so it can be used by
``app.py``, ``scheduler.py``, ``web_app.py`` and tests without cycles.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR_ENV = "AVITO_DATA_DIR"
APP_VERSION = "1.3.1"


@dataclass(frozen=True)
class PathConfig:
    """Resolved paths used by every component."""

    data_dir: Path | None
    db_path: Path
    backup_dir: Path
    logs_dir: Path
    scheduler_log_path: Path
    collector_log_path: Path
    results_dir: Path
    diagnostics_dir: Path
    stop_file: Path
    lock_file: Path

    def ensure_directories(self) -> None:
        """Create the data-dir structure before the first write.

        Without ``data_dir`` the historical lazy creation is kept: components
        create ``results/``, ``backups/`` and log parents themselves.
        """
        if self.data_dir is None:
            return
        for path in (
            self.data_dir,
            self.backup_dir,
            self.logs_dir,
            self.results_dir,
            self.diagnostics_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def _resolve(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def resolve_paths(
    data_dir: str | Path | None = None,
    db: str | Path | None = None,
    log_file: str | Path | None = None,
    stop_file: str | Path | None = None,
    collector_log_file: str | Path | None = None,
    results_dir: str | Path | None = None,
    diagnostics_dir: str | Path | None = None,
    project_root: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> PathConfig:
    """Resolve all application paths.

    ``data_dir`` wins over ``AVITO_DATA_DIR``.  Explicit file/directory
    arguments win over the corresponding data-dir defaults.
    """
    root = _resolve(project_root or PROJECT_ROOT)
    environment = os.environ if env is None else env
    raw_data_dir = data_dir if data_dir is not None else environment.get(
        DATA_DIR_ENV
    )
    resolved_data_dir = _resolve(raw_data_dir) if raw_data_dir else None

    if resolved_data_dir is not None:
        db_path = resolved_data_dir / "avito_hunter.db"
        backup_dir = resolved_data_dir / "backups"
        logs_dir = resolved_data_dir / "logs"
        scheduler_log_path = logs_dir / "scheduler.log"
        collector_log_path = logs_dir / "scheduler_collector.log"
        results = resolved_data_dir / "results"
        diagnostics = resolved_data_dir / "diagnostics"
        stop = resolved_data_dir / "scheduler.stop"
    else:
        db_path = root / "avito_hunter.db"
        backup_dir = db_path.parent / "backups"
        logs_dir = root
        scheduler_log_path = root / "scheduler.log"
        collector_log_path = root / "scheduler_collector.log"
        results = root / "results"
        diagnostics = root / "results" / "diagnostics"
        stop = root / "scheduler.stop"

    if db is not None:
        db_path = _resolve(db)
        backup_dir = db_path.parent / "backups"
    if log_file is not None:
        scheduler_log_path = _resolve(log_file)
        logs_dir = scheduler_log_path.parent
    if stop_file is not None:
        stop = _resolve(stop_file)
    if collector_log_file is not None:
        collector_log_path = _resolve(collector_log_file)
    if results_dir is not None:
        results = _resolve(results_dir)
    if diagnostics_dir is not None:
        diagnostics = _resolve(diagnostics_dir)

    return PathConfig(
        data_dir=resolved_data_dir,
        db_path=db_path,
        backup_dir=backup_dir,
        logs_dir=logs_dir,
        scheduler_log_path=scheduler_log_path,
        collector_log_path=collector_log_path,
        results_dir=results,
        diagnostics_dir=diagnostics,
        stop_file=stop,
        lock_file=db_path.with_suffix(".lock"),
    )
