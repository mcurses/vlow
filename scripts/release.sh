#!/usr/bin/env bash
# Release vlow X.Y.Z from this Mac, unattended after the first keychain prompt:
#
#   scripts/release.sh X.Y.Z docs/releases/X.Y.Z.md          # release
#   scripts/release.sh --check X.Y.Z docs/releases/X.Y.Z.md  # only the checks
#
# 1. checks: on main, nothing uncommitted but the notes file, the notes file
#    not empty, X.Y.Z newer than the latest GitHub release, no tag vX.Y.Z
#    here or on GitHub, a Developer ID identity and a notarytool profile
#    in the keychain, gh logged in;
# 2. sets the version in pyproject.toml and uv.lock and commits
#    "Release X.Y.Z" together with the notes;
# 3. builds, signs and notarizes the DMG (scripts/build-release.sh);
# 4. pushes main and publishes the GitHub release vX.Y.Z with the DMG and
#    the notes.
#
# If a step after the commit fails, run the same command again: it finds
# its own "Release X.Y.Z" commit and carries on from the build.
# The Homebrew cask is not touched here (CI's bump-cask job or by hand).
#
# Env: VLOW_SIGN_IDENTITY (default: the keychain's first "Developer ID
# Application" identity), VLOW_NOTARY_PROFILE (default "vlow").
set -euo pipefail

CHECK_ONLY=0
if [ "${1:-}" = "--check" ]; then CHECK_ONLY=1; shift; fi
[ $# -eq 2 ] || { echo "usage: scripts/release.sh [--check] X.Y.Z <notes file>" >&2; exit 2; }

VERSION="${1#v}"
NOTES="$2"
REPO="mcurses/vlow"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

die() { echo "release: $*" >&2; exit 1; }
log() { echo "==> $*"; }

# --- checks -----------------------------------------------------------------
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must be X.Y.Z, got '$1'"
[ -s "$NOTES" ] || die "notes file '$NOTES' is missing or empty"
NOTES_REL="$(python3 -c 'import os,sys; print(os.path.relpath(os.path.realpath(sys.argv[1])))' "$NOTES")"
case "$NOTES_REL" in ../*) die "notes file must be inside the repo" ;; esac

[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "not on main"
DIRTY="$(git status --porcelain --untracked-files=all | awk '{print $NF}' | grep -vxF "$NOTES_REL" || true)"
[ -z "$DIRTY" ] || die "uncommitted changes besides the notes: $(echo $DIRTY)"

CURRENT="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)"
RESUME=0
if [ "$CURRENT" = "$VERSION" ] && [ "$(git log -1 --format=%s)" = "Release $VERSION" ]; then
  RESUME=1   # an earlier run committed the release and failed later
fi

gh auth status >/dev/null 2>&1 || die "gh is not logged in (gh auth login)"
PUBLIC="$(gh release view --repo "$REPO" --json tagName -q .tagName 2>/dev/null || echo v0.0.0)"
PUBLIC="${PUBLIC#v}"
newest="$(printf '%s\n%s\n' "$PUBLIC" "$VERSION" | sort -V | tail -1)"
[ "$VERSION" != "$PUBLIC" ] && [ "$newest" = "$VERSION" ] || die "$VERSION is not newer than the released $PUBLIC"
if [ "$RESUME" = 0 ]; then
  newest="$(printf '%s\n%s\n' "$CURRENT" "$VERSION" | sort -V | tail -1)"
  [ "$VERSION" != "$CURRENT" ] && [ "$newest" = "$VERSION" ] || die "$VERSION is not newer than pyproject's $CURRENT"
fi
git rev-parse -q --verify "refs/tags/v$VERSION" >/dev/null && die "tag v$VERSION exists here"
[ -z "$(git ls-remote --tags origin "refs/tags/v$VERSION")" ] || die "tag v$VERSION exists on GitHub"

if [ -z "${VLOW_SIGN_IDENTITY:-}" ]; then
  VLOW_SIGN_IDENTITY="$(security find-identity -v -p codesigning \
    | sed -n 's/.*"\(Developer ID Application: .*\)"/\1/p' | head -1)"
fi
[ -n "$VLOW_SIGN_IDENTITY" ] || die "no Developer ID Application identity in the keychain"
PROFILE="${VLOW_NOTARY_PROFILE:-vlow}"
xcrun notarytool history --keychain-profile "$PROFILE" >/dev/null 2>&1 \
  || die "notarytool profile '$PROFILE' missing or rejected (xcrun notarytool store-credentials $PROFILE …)"

log "checks passed: $PUBLIC → $VERSION, signing as $VLOW_SIGN_IDENTITY"
[ "$CHECK_ONLY" = 1 ] && exit 0

# --- version commit ---------------------------------------------------------
if [ "$RESUME" = 1 ]; then
  log "resuming: Release $VERSION is already committed"
else
  log "setting version $VERSION"
  sed -i '' "s/^version = \"$CURRENT\"/version = \"$VERSION\"/" pyproject.toml
  uv lock --quiet
  git add pyproject.toml uv.lock "$NOTES_REL"
  git commit --quiet -m "Release $VERSION"
fi

# --- build ------------------------------------------------------------------
log "building, signing and notarizing"
VLOW_SIGN_IDENTITY="$VLOW_SIGN_IDENTITY" VLOW_NOTARY_PROFILE="$PROFILE" VLOW_NOTARIZE=1 \
  VLOW_VERSION="$VERSION" scripts/build-release.sh
DMG="dist/vlow-$VERSION-arm64.dmg"
[ -f "$DMG" ] || die "build finished without $DMG"
spctl -a -t open --context context:primary-signature "$DMG" 2>/dev/null \
  || die "$DMG does not pass Gatekeeper"

# --- publish ----------------------------------------------------------------
log "pushing main"
git push --quiet origin main
log "publishing v$VERSION"
gh release create "v$VERSION" "$DMG" --repo "$REPO" --target "$(git rev-parse HEAD)" \
  --title "v$VERSION" --notes-file "$NOTES_REL"
git fetch --quiet --tags origin
log "released: $(gh release view "v$VERSION" --repo "$REPO" --json url -q .url)"
