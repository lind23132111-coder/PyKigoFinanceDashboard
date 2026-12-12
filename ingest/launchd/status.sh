#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INGEST_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LABEL="com.kigochen.finance-ingest"
PLIST_DEST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LOG_DIR="$HOME/Library/Logs/finance-ingest"
HEALTH_FILE="$LOG_DIR/health.json"
LOCK_FILE="$HOME/Library/Caches/finance-ingest/ingest.lock"
SCHEMA="${1:-public}"

echo "=== Launchd Agent Status ($LABEL) ==="
if [[ -f "$PLIST_DEST" ]]; then
  echo "Plist: installed at $PLIST_DEST"
else
  echo "Plist: NOT installed ($PLIST_DEST)"
fi

if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "launchctl: LOADED"
  launchctl list "$LABEL" 2>/dev/null || true
elif launchctl list 2>/dev/null | grep -q "$LABEL"; then
  echo "launchctl: LOADED (legacy list)"
else
  echo "launchctl: NOT loaded (ready-to-enable)"
fi

echo ""
echo "=== Lock & Health ==="
if [[ -f "$LOCK_FILE" ]]; then
  echo "Lock file: present ($LOCK_FILE)"
else
  echo "Lock file: absent"
fi

if [[ -f "$HEALTH_FILE" ]]; then
  echo "health.json:"
  cat "$HEALTH_FILE"
  echo ""
else
  echo "health.json: not found ($HEALTH_FILE)"
fi

if [[ -x "$INGEST_DIR/.venv/bin/finance-ingest" ]]; then
  echo ""
  echo "=== Pipeline Status ($SCHEMA) ==="
  "$INGEST_DIR/.venv/bin/finance-ingest" status --schema "$SCHEMA" || echo "finance-ingest status unavailable (check Keychain/config)"
fi
