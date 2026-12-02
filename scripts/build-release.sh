#!/usr/bin/env bash
# Build a self-contained, redistributable vlow.app and wrap it in a DMG.
#
#   dist/release/vlow.app          the bundle
#   dist/vlow-<version>-arm64.dmg  what people download
#
# Unlike scripts/build-app-bundle.sh (a thin wrapper around the local .venv
# for launchd), this bundle carries its own CPython (python-build-standalone
# via uv), all dependencies, the glass dylib and the icons, so it runs on any
# Apple Silicon Mac with macOS 14+ (the glass overlay needs macOS 26).
#
# Environment:
#   VLOW_VERSION          version string for Info.plist / DMG name
#                         (default: version from pyproject.toml)
#   VLOW_SIGN_IDENTITY    codesign identity; default "-" = ad-hoc.
#                         Set to "Developer ID Application: …" for a real
#                         signature (enables hardened runtime + timestamp).
#   VLOW_NOTARIZE=1       after signing, notarize + staple the .app, then the
#                         DMG. Credentials: APPLE_ID, APPLE_TEAM_ID and
#                         APPLE_APP_PASSWORD if set (CI), otherwise the
#                         notarytool keychain profile VLOW_NOTARY_PROFILE
#                         (default "vlow"; create it once with
#                         `xcrun notarytool store-credentials vlow --key …`).
#   VLOW_SKIP_DMG=1       stop after the .app (faster local iteration)
#   VLOW_PHASE            all (default) | build | sign. CI runs "build"
#                         without any secret (an ad-hoc signed, smoke-tested
#                         .app), then "sign" with only the signing secrets:
#                         re-sign that .app, notarize, DMG. The build runs
#                         third-party installers; the secrets never meet them.
#
# Requirements: uv, Xcode 26 (clang, swiftc w/ macOS 26 SDK, actool for the .icon).

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="$PROJECT_DIR/dist/release"
APP="$OUT_DIR/vlow.app"
CONTENTS="$APP/Contents"
PY_DST="$CONTENTS/Resources/python"
PY_MINOR="3.12"
MIN_MACOS="14.0"
ARCH="arm64"

VERSION="${VLOW_VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$PROJECT_DIR/pyproject.toml")}"
VERSION="${VERSION#v}"
SIGN_IDENTITY="${VLOW_SIGN_IDENTITY:--}"
DMG="$PROJECT_DIR/dist/vlow-$VERSION-$ARCH.dmg"
PHASE="${VLOW_PHASE:-all}"
case "$PHASE" in
  all|sign) ;;
  build) SIGN_IDENTITY="-" ;;
  *) echo "Error: VLOW_PHASE must be all, build or sign" >&2; exit 1 ;;
esac

log() { printf '\n==> %s\n' "$*"; }

# Submit a file to Apple's notary service and wait for the verdict. On
# rejection, print Apple's log, which names the offending binaries.
notarize() {
  local file="$1" out id
  local creds
  if [ -n "${APPLE_ID:-}" ]; then
    : "${APPLE_TEAM_ID:?}" "${APPLE_APP_PASSWORD:?}"
    creds=(--apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" --password "$APPLE_APP_PASSWORD")
  else
    creds=(--keychain-profile "${VLOW_NOTARY_PROFILE:-vlow}")
  fi
  out="$(xcrun notarytool submit "$file" "${creds[@]}" --wait 2>&1)" || true
  echo "$out"
  if ! grep -q 'status: Accepted' <<<"$out"; then
    id="$(sed -n 's/^ *id: //p' <<<"$out" | head -1)"
    [ -n "$id" ] && xcrun notarytool log "$id" "${creds[@]}" >&2 || true
    echo "Error: notarization of $(basename "$file") was not accepted" >&2
    exit 1
  fi
}

if [ "$PHASE" = "sign" ]; then
  [ -x "$CONTENTS/MacOS/vlow" ] || { echo "Error: no built $APP to sign (run VLOW_PHASE=build first)" >&2; exit 1; }
else
command -v uv >/dev/null || { echo "Error: uv not found" >&2; exit 1; }
command -v clang >/dev/null || { echo "Error: clang not found — install Xcode CLT" >&2; exit 1; }

# --- 1. Native pieces -------------------------------------------------------
log "Building glass overlay dylib"
"$PROJECT_DIR/scripts/build-glass.sh"

# --- 2. Relocatable CPython --------------------------------------------------
log "Fetching python-build-standalone $PY_MINOR via uv"
uv python install "$PY_MINOR"
# cd away from the repo so uv doesn't hand us the project .venv.
PY_SRC="$(cd / && { uv python find --managed-python "$PY_MINOR" 2>/dev/null \
      || uv python find --python-preference only-managed "$PY_MINOR"; })"
# Physical path: on CI the install dir is reached through a symlink, and
# `cp -R` of a symlinked directory copies the *link*, leaving the bundle
# pointing outside itself (codesign: "invalid destination for symbolic link").
PY_ROOT="$(cd "$(dirname "$PY_SRC")/.." && pwd -P)"
echo "    using $PY_ROOT"

rm -rf "$APP"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources" "$CONTENTS/Frameworks"
cp -R "$PY_ROOT/" "$PY_DST"
[ -d "$PY_DST" ] && [ ! -L "$PY_DST" ] || { echo "Error: $PY_DST is not a real directory" >&2; exit 1; }
# Our copy is not uv-managed anymore; let `uv pip` install into it.
rm -f "$PY_DST/lib/python$PY_MINOR/EXTERNALLY-MANAGED"
PY="$PY_DST/bin/python$PY_MINOR"
PY_PREFIX="$("$PY" -c 'import sys; print(sys.prefix)')"
case "$PY_PREFIX" in
  "$PY_DST"*) ;;
  *) echo "Error: bundled python resolves to $PY_PREFIX, not inside the bundle" >&2; exit 1 ;;
esac

# --- 3. Launcher -------------------------------------------------------------
# Must be compiled while include/ still exists (it is trimmed below).
log "Compiling launcher"
clang -O2 -mmacosx-version-min="$MIN_MACOS" -arch "$ARCH" \
  -I"$PY_DST/include/python$PY_MINOR" -L"$PY_DST/lib" -lpython"$PY_MINOR" \
  -o "$CONTENTS/MacOS/vlow" "$PROJECT_DIR/native/launcher.c"
# libpython's install name is a build-machine path; point the launcher at the
# copy inside the bundle instead.
OLD_LIBPY="$(otool -L "$CONTENTS/MacOS/vlow" | awk '/libpython/{print $1}')"
install_name_tool -change "$OLD_LIBPY" \
  "@executable_path/../Resources/python/lib/libpython$PY_MINOR.dylib" \
  "$CONTENTS/MacOS/vlow"

# --- 4. Dependencies (from uv.lock) ------------------------------------------
log "Installing locked dependencies into the bundle"
REQ="$(mktemp -t vlow-req).txt"
(cd "$PROJECT_DIR" && uv export --frozen --no-dev --no-emit-project --no-hashes -o "$REQ" >/dev/null)
uv pip install --python "$PY" --compile-bytecode -r "$REQ"
# --no-cache: uv keys source-tree builds on pyproject.toml, not on the
# sources, so a cached wheel would silently ship stale code.
uv pip install --python "$PY" --compile-bytecode --no-deps --no-cache "$PROJECT_DIR"
rm -f "$REQ"

# torch is a declared mlx-whisper dependency but only imported by its
# PyTorch → MLX weight-conversion module, which vlow never touches. ~400 MB.
log "Removing torch (unused at runtime)"
uv pip uninstall --python "$PY" torch sympy mpmath networkx

# --- 5. Trim + precompile ------------------------------------------------------
log "Trimming the Python tree"
"$PY" -m compileall -q -j0 "$PY_DST/lib/python$PY_MINOR" >/dev/null || true
(
  cd "$PY_DST"
  rm -rf bin include share lib/pkgconfig lib/tcl8 lib/tcl8.6 lib/tk8.6 lib/itcl* lib/thread* lib/libtcl* lib/libtk*
  cd "lib/python$PY_MINOR"
  rm -rf test idlelib tkinter turtledemo ensurepip lib-dynload/_tkinter* config-*
)

# --- 6. Resources + Info.plist ------------------------------------------------
log "Copying resources"
# The icon in its four macOS appearances (light, dark, clear, tinted):
# Assets.car for macOS 11+, AppIcon.icns (up to 1024 px) for older readers.
# Needs the Xcode 26 toolchain to read the .icon bundle.
xcrun actool "$PROJECT_DIR/assets/AppIcon.icon" --compile "$CONTENTS/Resources" \
  --platform macosx --minimum-deployment-target 14.0 --app-icon AppIcon \
  --standalone-icon-behavior all \
  --output-partial-info-plist "$(mktemp -t vlow-icon-plist)" >/dev/null
cp -R "$PROJECT_DIR/assets/menubar" "$CONTENTS/Resources/menubar"
cp "$PROJECT_DIR/dist/libVlowGlass.dylib" "$CONTENTS/Frameworks/libVlowGlass.dylib"

cat > "$CONTENTS/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>vlow</string>
    <key>CFBundleIdentifier</key>
    <string>com.vlow</string>
    <key>CFBundleName</key>
    <string>vlow</string>
    <key>CFBundleDisplayName</key>
    <string>vlow</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIconName</key>
    <string>AppIcon</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundleVersion</key>
    <string>$VERSION</string>
    <key>LSMinimumSystemVersion</key>
    <string>$MIN_MACOS</string>
    <key>LSArchitecturePriority</key>
    <array><string>$ARCH</string></array>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>vlow records your voice to transcribe it, on this Mac or at AssemblyAI if you chose it in Settings. Meetings (three taps) always go to AssemblyAI.</string>
    <key>NSHumanReadableCopyright</key>
    <string>vlow — local voice dictation</string>
</dict>
</plist>
PLIST
printf 'APPL????' > "$CONTENTS/PkgInfo"

fi  # end of the build steps (skipped by VLOW_PHASE=sign)

# --- 7. Sign -----------------------------------------------------------------
log "Signing (identity: $SIGN_IDENTITY)"
SIGN_ARGS=(--force --sign "$SIGN_IDENTITY")
if [ "$SIGN_IDENTITY" != "-" ]; then
  SIGN_ARGS+=(--timestamp --options runtime)
fi
# Every Mach-O inside must carry a signature before the outer bundle is sealed
# (notarization rejects unsigned nested code; ad-hoc keeps Gatekeeper's
# "damaged app" check quiet).
find "$CONTENTS/Resources/python" -type f \( -name '*.so' -o -name '*.dylib' \) -print0 \
  | xargs -0 codesign "${SIGN_ARGS[@]}"
codesign "${SIGN_ARGS[@]}" "$CONTENTS/Frameworks/libVlowGlass.dylib"
codesign "${SIGN_ARGS[@]}" --entitlements "$PROJECT_DIR/scripts/entitlements.plist" "$APP"
codesign --verify --deep --strict --verbose=1 "$APP"

# --- 8. Smoke test -------------------------------------------------------------
log "Smoke test: importing the app stack from inside the bundle"
# A clean environment: whatever credentials this process holds stay out of
# the bundled code.
env -i HOME="$HOME" PATH=/usr/bin:/bin TMPDIR="${TMPDIR:-/tmp}" "$CONTENTS/MacOS/vlow" selftest --bundled
echo "Built $APP ($(du -sh "$APP" | cut -f1))"
[ "$PHASE" = "build" ] && exit 0

# Staple the .app itself, not just the DMG: an app dragged out of a stapled
# DMG carries no ticket of its own and needs Apple's servers for its first
# Gatekeeper check.
if [ "${VLOW_NOTARIZE:-}" = "1" ]; then
  [ "$SIGN_IDENTITY" != "-" ] || { echo "Error: VLOW_NOTARIZE needs VLOW_SIGN_IDENTITY" >&2; exit 1; }
  log "Notarizing the app"
  APP_ZIP="$(mktemp -d -t vlow-notary)/vlow.zip"
  ditto -c -k --keepParent "$APP" "$APP_ZIP"
  notarize "$APP_ZIP"
  rm -rf "$(dirname "$APP_ZIP")"
  xcrun stapler staple "$APP"
fi

[ "${VLOW_SKIP_DMG:-}" = "1" ] && exit 0

# --- 9. DMG --------------------------------------------------------------------
log "Creating DMG"
STAGING="$(mktemp -d -t vlow-dmg)"
cp -R "$APP" "$STAGING/vlow.app"
ln -s /Applications "$STAGING/Applications"
rm -f "$DMG"
# hdiutil occasionally fails with "Resource busy" on CI runners; retry.
for attempt in 1 2 3; do
  if hdiutil create -volname "vlow $VERSION" -srcfolder "$STAGING" -ov -format UDZO \
       -imagekey zlib-level=9 "$DMG" >/dev/null; then break; fi
  [ "$attempt" = 3 ] && { echo "hdiutil create failed" >&2; exit 1; }
  sleep 5
done
rm -rf "$STAGING"
if [ "$SIGN_IDENTITY" != "-" ]; then
  codesign --force --sign "$SIGN_IDENTITY" --timestamp "$DMG"
fi

if [ "${VLOW_NOTARIZE:-}" = "1" ]; then
  log "Notarizing the DMG"
  notarize "$DMG"
  xcrun stapler staple "$DMG"
fi

echo "Built $DMG ($(du -sh "$DMG" | cut -f1))"
