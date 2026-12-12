#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INGEST_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$INGEST_DIR/.." && pwd)"
TEMPLATE_PATH="$SCRIPT_DIR/com.kigochen.finance-ingest.plist.template"
LAUNCH_AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST_DEST="$LAUNCH_AGENTS_DIR/com.kigochen.finance-ingest.plist"
LOG_DIR="$HOME/Library/Logs/finance-ingest"
CACHE_DIR="$HOME/Library/Caches/finance-ingest"
LABEL="com.kigochen.finance-ingest"

LOAD_AGENT=false
for arg in "$@"; do
  case "$arg" in
    --load)
      LOAD_AGENT=true
      ;;
    -h|--help)
      echo "Usage: $(basename "$0") [--load]"
      echo "  Renders plist to $PLIST_DEST and validates with plutil -lint."
      echo "  Does NOT activate launchd unless --load is explicitly passed."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$LAUNCH_AGENTS_DIR" "$LOG_DIR" "$CACHE_DIR"

sed \
  -e "s|__REPO_ROOT__|$REPO_ROOT|g" \
  -e "s|__HOME__|$HOME|g" \
  "$TEMPLATE_PATH" > "$PLIST_DEST"

plutil -lint "$PLIST_DEST"
echo "Installed plist: $PLIST_DEST"
echo "Log directory:   $LOG_DIR"
echo "Cache directory: $CACHE_DIR"

if [[ "$LOAD_AGENT" == "true" ]]; then
  DOMAIN="gui/$(id -u)"
  launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  launchctl bootstrap "$DOMAIN" "$PLIST_DEST"
  echo "Loaded launchd agent: $LABEL"
else
  echo ""
  echo "Ready-to-enable (NOT loaded into launchctl)."
  echo "Complete Keychain setup, accounts.yaml, and rules.yaml first, then enable manually with:"
  echo "  launchctl bootstrap gui/$(id -u) \"$PLIST_DEST\""
fi
