#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$PROJECT_ROOT/dist"
STAGE_DIR="$SCRIPT_DIR/build/deb-stage"
PKG_NAME="actionlens-desktop"
VERSION="1.0.0"
ARCH="amd64"
DEB_OUT="$DIST_DIR/${PKG_NAME}_${VERSION}_${ARCH}.deb"

ELECTRON_DIST="$SCRIPT_DIR/node_modules/electron/dist"
if [[ ! -d "$ELECTRON_DIST" ]]; then
  echo "ERROR: Electron binary not found at $ELECTRON_DIST. Run 'npm install' first." >&2
  exit 1
fi

mkdir -p "$SCRIPT_DIR/assets" "$DIST_DIR"

# Generate 512x512 PNG icon from official untouched 1:1 ActionLens logo.jpeg
/usr/bin/python3 - <<PY
from PIL import Image
im = Image.open("$PROJECT_ROOT/frontend/assets/logo.jpeg")
im = im.resize((512, 512), Image.Resampling.LANCZOS)
im.save("$SCRIPT_DIR/assets/icon.png", format="PNG")
PY

rm -rf "$STAGE_DIR"
mkdir -p \
  "$STAGE_DIR/DEBIAN" \
  "$STAGE_DIR/opt/$PKG_NAME/resources/app" \
  "$STAGE_DIR/usr/bin" \
  "$STAGE_DIR/usr/share/applications" \
  "$STAGE_DIR/usr/share/icons/hicolor/512x512/apps"

# Copy Electron runtime + app files (NO secrets, NO backend .env, NO SQLite DB)
cp -a "$ELECTRON_DIST/." "$STAGE_DIR/opt/$PKG_NAME/"
cp "$SCRIPT_DIR/package.json" "$STAGE_DIR/opt/$PKG_NAME/resources/app/package.json"
cp "$SCRIPT_DIR/main.js" "$STAGE_DIR/opt/$PKG_NAME/resources/app/main.js"
cp -a "$SCRIPT_DIR/assets" "$STAGE_DIR/opt/$PKG_NAME/resources/app/assets"

# Remove Electron's default app.asar if present so resources/app is loaded cleanly
rm -f "$STAGE_DIR/opt/$PKG_NAME/resources/default_app.asar"

# Launcher wrapper in /usr/bin
cat > "$STAGE_DIR/usr/bin/$PKG_NAME" <<'EOF'
#!/usr/bin/env bash
exec /opt/actionlens-desktop/electron --no-sandbox "$@"
EOF
chmod 755 "$STAGE_DIR/usr/bin/$PKG_NAME"

# Desktop icon
cp "$SCRIPT_DIR/assets/icon.png" "$STAGE_DIR/usr/share/icons/hicolor/512x512/apps/$PKG_NAME.png"
chmod 644 "$STAGE_DIR/usr/share/icons/hicolor/512x512/apps/$PKG_NAME.png"

# Applications menu entry (supports launching standalone OR opening PDFs without replacing Evince)
cat > "$STAGE_DIR/usr/share/applications/$PKG_NAME.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Version=1.0
Name=ActionLens Desktop
GenericName=AI Document Intelligence
Comment=Launch ActionLens Desktop to analyze PDFs, emails, and notices with Gemini AI
Exec=/usr/bin/actionlens-desktop %F
Icon=actionlens-desktop
Terminal=false
Categories=Office;
MimeType=application/pdf;
StartupWMClass=actionlens-desktop
EOF
chmod 644 "$STAGE_DIR/usr/share/applications/$PKG_NAME.desktop"

INSTALLED_SIZE=$(du -sk "$STAGE_DIR" | cut -f1)

cat > "$STAGE_DIR/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Maintainer: ActionLens <support@actionlens.local>
Depends: libgtk-3-0, libnotify4, libnss3, libxss1, libxtst6, xdg-utils, libatspi2.0-0, libuuid1, libsecret-1-0
Description: ActionLens Desktop — AI Document Intelligence
 Native Ubuntu desktop application for ActionLens powered by Electron
 and the local FastAPI + Gemini AI + SQLite backend.
EOF

cat > "$STAGE_DIR/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t /usr/share/icons/hicolor || true
fi
EOF
chmod 755 "$STAGE_DIR/DEBIAN/postinst"

fakeroot dpkg-deb --build "$STAGE_DIR" "$DEB_OUT"
echo "Built Ubuntu .deb package: $DEB_OUT"
ls -lh "$DEB_OUT"
