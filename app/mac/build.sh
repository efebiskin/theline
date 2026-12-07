#!/bin/bash
# Builds "The Line.app" from main.swift with the Swift compiler already on the Mac (Xcode command line tools).
# Nothing is downloaded or installed.
#   ./build.sh            clone mode: app/mac/build/The Line.app, remembers the clone it was built from (LineRoot)
#   ./build.sh --bundle   bundled mode: app/mac/build/bundle/The Line.app carries its own program files in
#                         Contents/Resources/program; its data lives in ~/Library/Application Support/The Line
#   --python <dir>        (with --bundle; or env LINE_PYTHON_DIR) a relocatable Python ALREADY on disk at <dir>
#                         (<dir>/bin/python3, 3.9 or newer, with ssl and sqlite3) is copied into
#                         Contents/Resources/python and the app runs server.py with it. Without it, or when it is not
#                         usable, the app uses the Mac's own python3. No Python is ever fetched.
#   --zip                 (with --bundle) also app/mac/build/The-Line-<version>-mac.zip, with its size and SHA-256
#   --test                (with either) a build that can be driven by a test script; never the one the owner uses
# See PACKAGING.md.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/server.py" | head -1)"
TEST=0; BUNDLE=0; ZIP=0; PYDIR="${LINE_PYTHON_DIR:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --test) TEST=1 ;;
    --bundle) BUNDLE=1 ;;
    --zip) ZIP=1 ;;
    --python) [ $# -ge 2 ] || { echo "--python needs a folder" >&2; exit 2; }; PYDIR="$2"; shift ;;
    *) echo "unknown option: $1 (use --bundle, --python <dir>, --zip and/or --test)" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$PYDIR" ] && [ "$BUNDLE" = 0 ]; then echo "--python goes with --bundle" >&2; exit 2; fi
if [ "$ZIP" = 1 ] && [ "$BUNDLE" = 0 ]; then echo "--zip goes with --bundle" >&2; exit 2; fi
if [ "$ZIP" = 1 ] && [ "$TEST" = 1 ]; then echo "--zip makes a release package; a --test build is never one" >&2; exit 2; fi

# The Python to carry, checked before anything is built: it must already be on disk and run here.
PYVER=""
if [ -n "$PYDIR" ]; then
  PYDIR="${PYDIR%/}"
  if [ ! -x "$PYDIR/bin/python3" ]; then
    echo "--python $PYDIR: there is no runnable bin/python3 in it. Building without a Python inside the app." >&2
    PYDIR=""
  elif ! PYVER="$("$PYDIR/bin/python3" -I -c "import sys,ssl,sqlite3; assert sys.version_info >= (3, 9); print('%d.%d.%d' % sys.version_info[:3])" 2>/dev/null)" || [ -z "$PYVER" ]; then
    echo "--python $PYDIR: bin/python3 does not run, is older than 3.9, or lacks ssl/sqlite3. Building without a Python inside the app." >&2
    PYDIR=""; PYVER=""
  fi
fi

if [ "$BUNDLE" = 1 ]; then APP="$HERE/build/bundle/The Line.app"; else APP="$HERE/build/The Line.app"; fi
rm -rf "$APP"                                              # only this build's own output
mkdir -p "$APP/Contents/MacOS"
FLAGS=""; [ "$TEST" = 1 ] && FLAGS="-D TESTHOOK"
swiftc -O -swift-version 5 $FLAGS "$HERE/main.swift" -o "$APP/Contents/MacOS/TheLine" -framework Cocoa -framework WebKit
PY_KEY=()
if [ "$BUNDLE" = 1 ]; then
  # The program files only: no config.json, local/, room/, .git, windows/ or app/ (those are data or other builds).
  PROG="$APP/Contents/Resources/program"
  mkdir -p "$PROG/tools"
  for f in server.py index.html accounts.py keystore.py linecrypt.py local_tools.py phone_bridge.py qr.py relay_sync.py voice.py; do cp "$ROOT/$f" "$PROG/$f"; done
  rsync -a --exclude '__pycache__' --exclude '.DS_Store' "$ROOT/tools/" "$PROG/tools/"
  MODE_KEY=(-c "Add :LineBundled bool true")
  SHOWS="its own program files; data in ~/Library/Application Support/The Line"
  if [ -n "$PYDIR" ]; then
    ditto "$PYDIR" "$APP/Contents/Resources/python"
    PY_KEY=(-c "Add :LinePython string '$PYVER'")
    PYSAYS="Python $PYVER inside the app (copied from $PYDIR)"
  else
    PYSAYS="no Python inside the app: it will use the Mac's own python3 (3.9 or newer)"
  fi
else
  MODE_KEY=(-c "Add :LineRoot string '$ROOT'")
  SHOWS="$ROOT"
fi
/usr/libexec/PlistBuddy -c "Clear dict" \
  -c "Add :CFBundleName string 'The Line'" \
  -c "Add :CFBundleDisplayName string 'The Line'" \
  -c "Add :CFBundleIdentifier string studio.biskin.theline" \
  -c "Add :CFBundleExecutable string TheLine" \
  -c "Add :CFBundlePackageType string APPL" \
  -c "Add :CFBundleShortVersionString string ${VERSION:-0}" \
  -c "Add :CFBundleVersion string ${VERSION:-0}" \
  -c "Add :LSMinimumSystemVersion string 13.0" \
  -c "Add :NSHighResolutionCapable bool true" \
  "${MODE_KEY[@]}" ${PY_KEY[@]+"${PY_KEY[@]}"} \
  "$APP/Contents/Info.plist" >/dev/null
# Ad-hoc signature (no Developer ID): fine on this Mac; another Mac shows Gatekeeper's warning (see PACKAGING.md).
if ! SIGN_OUT="$(codesign --force --sign - "$APP" 2>&1)"; then echo "codesign failed: $SIGN_OUT" >&2; exit 1; fi
echo "Built: $APP (version ${VERSION:-0}, shows $SHOWS)"
if [ "$BUNDLE" = 1 ]; then echo "Python: $PYSAYS"; fi
if [ "$ZIP" = 1 ]; then
  ZIPF="$HERE/build/The-Line-${VERSION:-0}-mac.zip"
  rm -f "$ZIPF"                                            # only this package's own earlier copy
  ditto -c -k --norsrc --noextattr --noqtn --keepParent "$APP" "$ZIPF"   # no ._ metadata files in the download
  echo "Package: $ZIPF"
  echo "Size: $(stat -f %z "$ZIPF") bytes ($(du -h "$ZIPF" | cut -f1))"
  echo "SHA-256: $(shasum -a 256 "$ZIPF" | cut -d' ' -f1)"
fi
