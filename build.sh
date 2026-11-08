#!/usr/bin/env bash
# Build PDF Editor on macOS / Linux in a CLEAN virtual environment, so only the real
# dependencies (PySide6 + PyMuPDF) get bundled instead of everything in your global env.
#
# Usage (from the project folder):
#   ./build.sh            # build an app/folder in dist/  (faster startup)
#   ./build.sh --onefile  # build a single executable in dist/
#   ./build.sh --clean    # recreate the .venv from scratch, then build
set -e
cd "$(dirname "$0")"

VENV=".venv"
MODE="--onedir"
BUNDLE_ID=""
[ "$(uname)" = "Darwin" ] && BUNDLE_ID="com.openpdftools.pdfeditor"
for arg in "$@"; do
    case "$arg" in
        --clean) rm -rf "$VENV" ;;
        --onefile) MODE="--onefile" ;;
    esac
done

[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
PY="$VENV/bin/python"

echo "Installing dependencies (PySide6, PyMuPDF, PyInstaller) ..."
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r requirements.txt pyinstaller

# Regenerate assets/icon.* from assets/icon.png using the GLOBAL python (keep the build
# venv clean - Pillow there would make PyInstaller bundle PIL/numpy via PyMuPDF). Non-fatal.
echo "Generating icons from assets/icon.png ..."
python3 tools/make_icons.py || echo "Icon generation skipped (install Pillow in your global Python to enable)."

# Download the OCR language data (stdlib only). Non-fatal: without it OCR is just disabled.
echo "Fetching OCR language data ..."
"$PY" tools/get_tessdata.py || echo "OCR data download failed - building without OCR."
EXTRA=()
ls tessdata/*.traineddata >/dev/null 2>&1 && EXTRA=(--add-data "tessdata:tessdata")

# macOS uses .icns for the bundle icon; the whole assets/ folder is bundled either way.
if [ "$(uname)" = "Darwin" ]; then
    ICON=(--icon assets/icon.icns)
else
    ICON=()
fi

echo "Building with PyInstaller ($MODE) ..."
"$PY" -m PyInstaller --noconfirm --clean --windowed "$MODE" \
    --name "PDF Editor" \
    "${ICON[@]}" \
    --add-data "assets:assets" \
    "${EXTRA[@]}" \
    --exclude-module PIL --exclude-module numpy \
    ${BUNDLE_ID:+--osx-bundle-identifier "$BUNDLE_ID"} \
    main.py

# macOS: declare that the app opens PDFs, so it shows up in Finder's "Open With" list
# and can be made the default PDF app (Get Info -> Open with -> Change All...).
if [ "$(uname)" = "Darwin" ] && [ -d "dist/PDF Editor.app" ]; then
    APP="dist/PDF Editor.app"
    echo "Registering PDF document type in Info.plist ..."
    "$PY" - "$APP/Contents/Info.plist" <<'EOF'
import plistlib, sys
path = sys.argv[1]
with open(path, "rb") as f:
    info = plistlib.load(f)
info["CFBundleDocumentTypes"] = [{
    "CFBundleTypeName": "PDF Document",
    "CFBundleTypeRole": "Editor",
    "LSHandlerRank": "Default",
    "LSItemContentTypes": ["com.adobe.pdf"],
    "CFBundleTypeExtensions": ["pdf"],
    "CFBundleTypeIconFile": "icon.icns",
}]
info["NSHighResolutionCapable"] = True
with open(path, "wb") as f:
    plistlib.dump(info, f)
EOF
    # Editing Info.plist invalidates PyInstaller's ad-hoc signature; re-sign.
    codesign --force --deep --sign - "$APP"
    # Tell LaunchServices about the (updated) app.
    /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP" || true
fi

echo ""
echo "Done. Output in: $(pwd)/dist"
