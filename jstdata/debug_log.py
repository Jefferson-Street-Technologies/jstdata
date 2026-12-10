"""Append-only debug log under ``~/.jstdata/logs/debug.log``.

Used to diagnose TUI freezes (assistant open, etc.). Always flushes so a
hard-killed process still leaves a trail.
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

from .client import APP_DIR

_LOCK = threading.Lock()
_DEFAULT_NAME = "debug.log"


def log_path(*, app_dir: Optional[Path] = None, name: str = _DEFAULT_NAME) -> Path:
    root = Path(app_dir) if app_dir is not None else APP_DIR
    return root / "logs" / name


def debug_log(
    message: str,
    *,
    app_dir: Optional[Path] = None,
    name: str = _DEFAULT_NAME,
    **fields: Any,
) -> None:
    """Append one timestamped line; never raises."""
    try:
        path = log_path(app_dir=app_dir, name=name)
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        ms = int((time.time() % 1) * 1000)
        pid = os.getpid()
        tid = threading.current_thread().name
        extra = ""
        if fields:
            parts = []
            for key, value in fields.items():
                try:
                    parts.append(f"{key}={value!r}")
                except Exception:  # noqa: BLE001
                    parts.append(f"{key}=?")
            extra = " " + " ".join(parts)
        line = f"{ts}.{ms:03d} pid={pid} tid={tid} {message}{extra}\n"
        with _LOCK:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
    except Exception:  # noqa: BLE001
        return


def debug_exception(
    message: str,
    exc: BaseException,
    *,
    app_dir: Optional[Path] = None,
    name: str = _DEFAULT_NAME,
) -> None:
    debug_log(
        f"{message}: {type(exc).__name__}: {exc}",
        app_dir=app_dir,
        name=name,
    )
    try:
        tb = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        for line in tb.strip().splitlines():
            debug_log(f"  | {line}", app_dir=app_dir, name=name)
    except Exception:  # noqa: BLE001
        return
