#!/usr/bin/env bash
set -euo pipefail

APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons"
DESKTOP_TARGET="$APPS_DIR/actionlens.desktop"
ICON_TARGET="$ICONS_DIR/actionlens.jpeg"

if [[ -f "$DESKTOP_TARGET" ]]; then
  rm -f "$DESKTOP_TARGET"
  echo "Removed: $DESKTOP_TARGET"
else
  echo "Not installed: $DESKTOP_TARGET"
fi

if [[ -f "$ICON_TARGET" ]]; then
  rm -f "$ICON_TARGET"
  echo "Removed: $ICON_TARGET"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR"
fi

echo "ActionLens Ubuntu 'Open With' integration removed."
echo "Your ActionLens project files, .env, and SQLite database were not modified."
echo "Default PDF viewer: $(xdg-mime query default application/pdf 2>/dev/null || echo 'unknown')"
