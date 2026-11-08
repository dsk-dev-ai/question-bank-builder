#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ]; then
  echo "Missing .venv. Run scripts/dev_setup.sh first." >&2
  exit 1
fi
if ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "dpkg-deb is required to build a Debian package." >&2
  exit 1
fi

BUILD=1
if [ "${1:-}" = "--no-build" ]; then
  BUILD=0
elif [ "${1:-}" = "--rebuild" ]; then
  BUILD=1
fi

if [ "$BUILD" = "1" ]; then
  bash scripts/build_linux.sh
fi
if [ ! -x dist/QuestionBankBuilder/QuestionBankBuilder ]; then
  echo "Missing dist/QuestionBankBuilder. Run without --no-build first." >&2
  exit 1
fi

VERSION=$(PYTHONPATH=src .venv/bin/python -c 'import qbank; print(qbank.__version__)')
ARCH=${DEB_ARCH:-$(dpkg --print-architecture)}
PKG=question-bank-builder
ROOT="build/deb/${PKG}_${VERSION}_${ARCH}"
DEB="dist/${PKG}_${VERSION}_${ARCH}.deb"
DOC="$ROOT/usr/share/doc/$PKG"

rm -rf "$ROOT" "$DEB"
mkdir -p "$ROOT/opt" "$ROOT/usr/bin" "$ROOT/usr/share/applications" \
  "$ROOT/usr/share/icons/hicolor/scalable/apps" "$DOC" "$ROOT/DEBIAN"
cp -a dist/QuestionBankBuilder "$ROOT/opt/question-bank-builder"
install -Dm755 packaging/linux/launcher.sh "$ROOT/usr/bin/question-bank-builder"
install -Dm644 packaging/linux/question-bank-builder.desktop \
  "$ROOT/usr/share/applications/question-bank-builder.desktop"
install -Dm644 packaging/linux/question-bank-builder.svg \
  "$ROOT/usr/share/icons/hicolor/scalable/apps/question-bank-builder.svg"
install -Dm644 packaging/linux/copyright "$DOC/copyright"
install -Dm644 README.md "$DOC/README.md"
gzip -9nc packaging/linux/changelog > "$DOC/changelog.Debian.gz"

cat > "$ROOT/DEBIAN/postinst" <<'POSTINST'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
POSTINST
cat > "$ROOT/DEBIAN/postrm" <<'POSTRM'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
POSTRM
chmod 755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/postrm"

INSTALLED_SIZE=$(du -sk "$ROOT/opt" "$ROOT/usr" | awk '{total += $1} END {print total}')
cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: $PKG
Version: $VERSION
Architecture: $ARCH
Maintainer: dsk-dev-ai <dsk-dev-ai@users.noreply.github.com>
Installed-Size: $INSTALLED_SIZE
Depends: libc6 (>= 2.35), libstdc++6, libgcc-s1, libglib2.0-0, libzstd1, zlib1g, libfreetype6, libfontconfig1, libexpat1, libpng16-16, libx11-6, libx11-xcb1, libxcb1, libxcb-cursor0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-randr0, libxcb-render0, libxcb-render-util0, libxcb-shape0, libxcb-shm0, libxcb-sync1, libxcb-util1, libxcb-xfixes0, libxcb-xkb1, libxkbcommon0, libxkbcommon-x11-0, libgl1, libegl1, libdbus-1-3, libxrender1, libxext6, libxi6, libxtst6, libsm6, libice6
Recommends: tesseract-ocr, tesseract-ocr-mar, fonts-noto-core
Suggests: poppler-utils
Section: education
Priority: optional
Homepage: https://github.com/dsk-dev-ai/question-bank-builder
Description: Offline question bank builder for PDFs
 Extract, classify, review, and export question banks from PDF files.
 The desktop app keeps all PDFs and extracted content on the local computer.
 PDFium is bundled; Tesseract and Poppler are optional external tools.
CONTROL

dpkg-deb --build --root-owner-group "$ROOT" "$DEB" >/dev/null
echo "Built $DEB"
dpkg-deb --info "$DEB" | sed -n '1,20p'
