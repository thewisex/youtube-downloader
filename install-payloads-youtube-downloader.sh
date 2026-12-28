#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

mkdir -p "$DEST_DIR" "$ICON_DIR"
cp "$SRC_DIR/payloads-youtube-downloader.desktop" "$DEST_DIR/payloads-youtube-downloader.desktop"
cp "$SRC_DIR/payloads-youtube-downloader.svg" "$ICON_DIR/payloads-youtube-downloader.svg"
chmod +x "$SRC_DIR/run-payloads-youtube-downloader.sh"
chmod +x "$DEST_DIR/payloads-youtube-downloader.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DEST_DIR" >/dev/null 2>&1 || true
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "Installed Payloads YouTube Downloader to the applications menu."
