#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_MAIN="$APP_DIR/payloads_youtube_downloader.py"
HOME_PYTHON="$HOME/venv/bin/python3"
PROJECT_PYTHON="$APP_DIR/../.venv/bin/python3"
SYSTEM_PYTHON="/usr/bin/python3"
LOG_FILE="/tmp/payloads-youtube-downloader-launch.log"

if [ ! -d "$APP_DIR" ]; then
  echo "YouTube Downloader app folder not found: $APP_DIR" >&2
  exit 1
fi

if [ ! -f "$APP_MAIN" ]; then
  echo "YouTube Downloader main file not found: $APP_MAIN" >&2
  exit 1
fi

cd "$APP_DIR"

choose_python() {
  for candidate in "$HOME_PYTHON" "$PROJECT_PYTHON" "$SYSTEM_PYTHON"; do
    if [ -x "$candidate" ] && "$candidate" -c "from PyQt6.QtWidgets import QApplication" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

PYTHON_BIN="$(choose_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  {
    echo "==== $(date '+%Y-%m-%d %H:%M:%S') ===="
    echo "No Python interpreter with PyQt6.QtWidgets was found."
  } >> "$LOG_FILE"
  echo "No Python interpreter with PyQt6.QtWidgets was found for YouTube Downloader." >&2
  exit 1
fi

{
  echo "==== $(date '+%Y-%m-%d %H:%M:%S') ===="
  echo "Launching YouTube Downloader with: $PYTHON_BIN"
} >> "$LOG_FILE"

exec "$PYTHON_BIN" "$APP_MAIN" >> "$LOG_FILE" 2>&1
