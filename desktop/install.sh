#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BACKEND_VENV_PY="$PROJECT_ROOT/backend/venv/bin/python"
LOGO_SRC="$PROJECT_ROOT/frontend/assets/logo.jpeg"
HANDLER="$SCRIPT_DIR/open_in_actionlens.py"
TEMPLATE="$SCRIPT_DIR/actionlens.desktop.template"

APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons"
DESKTOP_TARGET="$APPS_DIR/actionlens.desktop"
ICON_TARGET="$ICONS_DIR/actionlens.jpeg"

if [[ -x "$BACKEND_VENV_PY" ]]; then
  PYTHON_BIN="$BACKEND_VENV_PY"
else
  PYTHON_BIN="$(command -v python3)"
fi

if [[ ! -f "$HANDLER" ]]; then
  echo "ERROR: Handler script not found: $HANDLER" >&2
  exit 1
fi

if [[ ! -f "$LOGO_SRC" ]]; then
  echo "ERROR: Official ActionLens logo not found: $LOGO_SRC" >&2
  exit 1
fi

# Verify httpx is available for the handler Python interpreter
if ! "$PYTHON_BIN" -c "import httpx" >/dev/null 2>&1; then
  echo "ERROR: Python interpreter '$PYTHON_BIN' is missing 'httpx'." >&2
  echo "Install backend dependencies first: pip install -r $PROJECT_ROOT/backend/requirements.txt" >&2
  exit 1
fi

PREV_DEFAULT="$(xdg-mime query default application/pdf 2>/dev/null || echo 'unknown')"

mkdir -p "$APPS_DIR" "$ICONS_DIR"
chmod +x "$HANDLER"

# Copy official untouched logo for Ubuntu desktop menu icon
cp "$LOGO_SRC" "$ICON_TARGET"

# Quote Exec paths safely for .desktop format
python3 - <<PY
from pathlib import Path

template = Path("$TEMPLATE").read_text(encoding="utf-8")

def desktop_quote(arg: str) -> str:
    if any(ch in arg for ch in ' \t\n"\'\\><~|&;\$*?#()\`'):
        escaped = arg.replace("\\\\", "\\\\\\\\").replace('"', '\\\\"')
        return f'"{escaped}"'
    return arg

rendered = (
    template
    .replace("@EXEC_PYTHON@", desktop_quote("$PYTHON_BIN"))
    .replace("@EXEC_HANDLER@", desktop_quote("$HANDLER"))
    .replace("@ICON_PATH@", "$ICON_TARGET")
)
Path("$DESKTOP_TARGET").write_text(rendered, encoding="utf-8")
PY

chmod 644 "$DESKTOP_TARGET"

if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$DESKTOP_TARGET"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR"
fi

NEW_DEFAULT="$(xdg-mime query default application/pdf 2>/dev/null || echo 'unknown')"

echo "Installed: $DESKTOP_TARGET"
echo "Icon:      $ICON_TARGET"
echo "Python:    $PYTHON_BIN"
echo "Handler:   $HANDLER"
echo "Default PDF viewer BEFORE: $PREV_DEFAULT"
echo "Default PDF viewer AFTER:  $NEW_DEFAULT"
echo ""
echo "Done! Right-click any PDF -> Open With -> ActionLens."
