#!/usr/bin/env bash
# Build the cmux CLI from this checkout, test it, and install it beside the
# cmux app for `claude-teams` launches. See README.md in this directory.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: scripts/claude-teams-cli/build.sh [--output PATH] [--check]

  --output PATH  where to install the CLI (default: $HOME/bin/cmux-fixed)
  --check        check the prerequisites and stop before fetching or building
  -h, --help     show this help

An existing file at PATH is kept as PATH.previous. The installed cmux app is
never changed.
USAGE
}

say() { printf '%s\n' "$*"; }
die() { printf 'build.sh: %s\n' "$*" >&2; exit 1; }

out="$HOME/bin/cmux-fixed"
check_only=0
while (($#)); do
  case "$1" in
    --output) (($# > 1)) || die "--output needs a path"; out="$2"; shift ;;
    --check) check_only=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done
[[ "$out" == /* ]] || out="$PWD/$out"
[[ ! -d "$out" ]] || die "--output is a directory; give a file path"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cache="$HOME/Library/Caches/cmux-claude-teams-cli"
derived="$cache/DerivedData"
log="$cache/build.log"
product="$derived/Build/Products/Release/cmux"

# Prerequisites. The Command Line Tools alone cannot build an Xcode project, so
# fall back to an installed Xcode when xcode-select points at them.
[[ "$(uname -s)" == Darwin ]] || die "macOS is required"
command -v git >/dev/null || die "git is required"
command -v python3 >/dev/null || die "python3 is required to run the tests"
git -C "$root" rev-parse --git-dir >/dev/null 2>&1 \
  || die "run this from a git clone, not a source archive"
if ! xcodebuild -version >/dev/null 2>&1 \
  && [[ -z "${DEVELOPER_DIR:-}" && -d /Applications/Xcode.app/Contents/Developer ]]; then
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi
xcodebuild -version >/dev/null 2>&1 \
  || die "no usable Xcode; install it, then run: sudo xcodebuild -license accept"
say "commit    : $(git -C "$root" log -1 --format='%h %s')"
say "toolchain : $(xcodebuild -version | tr '\n' ' ')"
say "output    : $out"
((check_only)) && exit 0

# Package resolution covers the whole project, so these two must exist even
# though the CLI links neither of them.
mkdir -p "$cache"
if [[ ! -f "$root/vendor/bonsplit/Package.swift" ]]; then
  say "fetching  : vendor/bonsplit"
  git -C "$root" submodule update -q --init vendor/bonsplit
fi
if [[ ! -d "$root/GhosttyKit.xcframework" ]]; then
  say "fetching  : prebuilt GhosttyKit.xcframework"
  ghostty_sha="$(git -C "$root" ls-tree HEAD ghostty | awk '{print $3}')"
  [[ -n "$ghostty_sha" ]] || die "could not read the pinned ghostty commit"
  (cd "$root" \
    && GHOSTTY_SHA="$ghostty_sha" GHOSTTYKIT_ARCHIVE_CACHE_DIR="$cache/ghosttykit" \
      ./scripts/download-prebuilt-ghosttykit.sh > "$cache/ghosttykit.log" 2>&1) \
    || { tail -20 "$cache/ghosttykit.log" >&2; die "GhosttyKit download failed"; }
fi

say "building  : log in $log"
# Build the locked dependency versions: otherwise Xcode may move to newer ones
# and rewrite Package.resolved in the checkout.
if ! xcodebuild -project "$root/cmux.xcodeproj" -scheme cmux-cli \
    -onlyUsePackageVersionsFromResolvedFile \
    -configuration Release -destination 'platform=macOS' \
    -derivedDataPath "$derived" -quiet \
    CODE_SIGN_IDENTITY=- CODE_SIGNING_ALLOWED=YES build > "$log" 2>&1; then
  tail -40 "$log" >&2
  die "build failed"
fi
[[ -x "$product" ]] || die "the build finished without a product"

# These tests run the built CLI against a mock app socket, not the live app.
for name in overflow_workspaces main_vertical tmux_sequence; do
  say "testing   : $name"
  CMUX_CLI_BIN="$product" python3 "$root/tests/test_cli_claude_teams_$name.py" \
    > "$cache/test-$name.log" 2>&1 \
    || { tail -20 "$cache/test-$name.log" >&2; die "test failed: $name; nothing installed"; }
done

# Rename into place: overwriting a signed binary that is running gets it killed.
mkdir -p "$(dirname "$out")"
install -m 0755 "$product" "$out.new"
[[ ! -e "$out" ]] || mv -f "$out" "$out.previous"
mv -f "$out.new" "$out"
say "installed : $out"
