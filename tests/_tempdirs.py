"""Temporary directories that are removed when the test process exits.

The tests are standalone scripts, so a plain ``tempfile.mkdtemp`` leaks a
directory on every run.  ``temp_dir`` keeps the ``TemporaryDirectory`` object
alive and removes all of them at interpreter exit.
"""

from __future__ import annotations

import atexit
import tempfile
from pathlib import Path

_DIRS: list[tempfile.TemporaryDirectory] = []


def temp_dir(prefix: str = "ah_test_") -> Path:
    directory = tempfile.TemporaryDirectory(
        prefix=prefix, ignore_cleanup_errors=True
    )
    _DIRS.append(directory)
    return Path(directory.name)


def _cleanup() -> None:
    for directory in _DIRS:
        try:
            directory.cleanup()
        except Exception:
            pass


atexit.register(_cleanup)
