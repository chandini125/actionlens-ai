#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$(cd "$SCRIPT_DIR/../frontend" && pwd)"
WWW_DIR="$SCRIPT_DIR/www"

rm -rf "$WWW_DIR"
mkdir -p "$WWW_DIR"
cp -a "$FRONTEND_DIR/." "$WWW_DIR/"
echo "Synced frontend -> $WWW_DIR"
