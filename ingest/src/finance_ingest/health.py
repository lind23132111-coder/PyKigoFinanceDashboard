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
def acquire_nonblocking_lock(lock_path: Path | None = None) -> Iterator[None]:
    target = lock_path or LOCK_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    fp = open(target, "w", encoding="utf-8")
    try:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        fp.close()
        raise AlreadyRunningError(f"Another run holds lock {target}") from exc
    try:
        yield
    finally:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        finally:
            fp.close()


def write_health(payload: dict[str, Any], health_path: Path = HEALTH_FILE) -> None:
    health_path.parent.mkdir(parents=True, exist_ok=True)
    raw_auth = payload.get("gws_auth_ok") if isinstance(payload.get("gws_auth_ok"), dict) else {}
    gws_auth_ok = {
        "kigo": bool(raw_auth.get("kigo", False)),
        "py": bool(raw_auth.get("py", False)),
    }
    record: dict[str, Any] = {
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "status": str(payload.get("status") or "ok"),
        "gws_auth_ok": gws_auth_ok,
        "keychain_locked": bool(payload.get("keychain_locked", False)),
        "sources_processed": int(payload.get("sources_processed") or 0),
        "expenses_inserted": int(payload.get("expenses_inserted") or 0),
        "expenses_reconciled": int(payload.get("expenses_reconciled") or 0),
        "failures": list(payload.get("failures") or []),
    }
    health_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


def read_health(health_path: Path = HEALTH_FILE) -> dict[str, Any] | None:
    """Read health.json if present and valid JSON; return None otherwise."""
    if not health_path.exists():
        return None
    try:
        data = json.loads(health_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def notify_macos(title: str, message: str) -> None:
    """Best-effort macOS desktop notification via osascript."""
    safe_title = title.replace('"', "'")
    safe_msg = message.replace('"', "'")[:200]
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)
    except Exception:
        pass
