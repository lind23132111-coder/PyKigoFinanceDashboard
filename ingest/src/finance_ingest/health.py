"""Health status ledger (health.json), non-blocking lockfile, and macOS desktop alerts."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
from typing import Any, Iterator

LOG_DIR = Path.home() / "Library" / "Logs" / "finance-ingest"
CACHE_DIR = Path.home() / "Library" / "Caches" / "finance-ingest"
HEALTH_FILE = LOG_DIR / "health.json"
LOCK_FILE = CACHE_DIR / "ingest.lock"


class AlreadyRunningError(RuntimeError):
    """Raised when another finance-ingest process already holds the lockfile."""


@contextmanager
def acquire_nonblocking_lock(lock_path: Path = LOCK_FILE) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        fp.close()
        raise AlreadyRunningError(f"Another run holds lock {lock_path}") from exc
    try:
        yield
    finally:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        finally:
            fp.close()


def write_health(payload: dict[str, Any], health_path: Path = HEALTH_FILE) -> None:
    health_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        **payload,
    }
    health_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


def notify_macos(title: str, message: str) -> None:
    """Best-effort macOS desktop notification via osascript."""
    safe_title = title.replace('"', "'")
    safe_msg = message.replace('"', "'")[:200]
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)
    except Exception:
        pass
