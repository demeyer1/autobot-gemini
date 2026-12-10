#!/usr/bin/env bash
# Official CUA Driver bootstrapper & Apple code-signature verifier for macOS.
# Never redistributes binaries; installs/updates from official trycua/cua channels.
set -euo pipefail

MIN_VERSION="0.70.0"
EXPECTED_BUNDLE_ID="com.trycua.driver"
EXPECTED_TEAM_ID="YCK386LBJ7"
APP_PATH="/Applications/CuaDriver.app"
APP_BIN="$APP_PATH/Contents/MacOS/cua-driver"
LOCAL_BIN="$HOME/.local/bin/cua-driver"
PLIST_DST="$HOME/Library/LaunchAgents/com.trycua.cua-driver.plist"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PLIST_TMPL="$REPO_ROOT/templates/com.trycua.cua-driver.plist.tmpl"

CUA_MODE="${CUA_DRIVER_PERMISSION_MODE:-standard}"
FORCE_UPDATE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      CUA_MODE="${2:-standard}"
      shift 2
      ;;
    --update)
      FORCE_UPDATE=1
      shift
      ;;
    --min-version)
      MIN_VERSION="${2:-0.70.0}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "[bootstrap_cua_driver] macOS is required for CuaDriver.app." >&2
  exit 1
fi

version_lt() {
  python3 - "$1" "$2" <<'PY'
import re, sys
def parse(v):
    nums = [int(x) for x in re.findall(r"\d+", v)]
    return tuple(nums[:3] + [0] * max(0, 3 - len(nums)))
sys.exit(0 if parse(sys.argv[1]) < parse(sys.argv[2]) else 1)
PY
}

if [[ ! -x "$APP_BIN" ]]; then
  echo "[bootstrap_cua_driver] Installing official cua-driver from trycua/cua..."
  curl -fsSL https://cua.ai/driver/_install-rust.sh | bash
fi

if [[ ! -x "$APP_BIN" ]]; then
  echo "[bootstrap_cua_driver] CuaDriver.app binary missing at $APP_BIN after install." >&2
  echo "Install manually from https://github.com/trycua/cua/releases and re-run." >&2
  exit 1
fi

mkdir -p "$HOME/.local/bin"
ln -sfn "$APP_BIN" "$LOCAL_BIN"

# Verify official Apple Developer TeamIdentifier & Bundle ID fail-closed
SIGN_INFO="$(/usr/bin/codesign -dv --verbose=4 "$APP_PATH" 2>&1 || true)"
if ! grep -q "Identifier=$EXPECTED_BUNDLE_ID" <<< "$SIGN_INFO"; then
  echo "[bootstrap_cua_driver] FAIL-CLOSED: Unexpected Bundle Identifier on $APP_PATH" >&2
  exit 1
fi
if ! grep -q "TeamIdentifier=$EXPECTED_TEAM_ID" <<< "$SIGN_INFO"; then
  echo "[bootstrap_cua_driver] FAIL-CLOSED: Unexpected Apple TeamIdentifier on $APP_PATH (expected $EXPECTED_TEAM_ID)" >&2
  exit 1
fi
echo "[bootstrap_cua_driver] Verified official Apple signature ($EXPECTED_BUNDLE_ID / $EXPECTED_TEAM_ID)."

CUR_VER="$("$LOCAL_BIN" --version 2>/dev/null | head -n 1 || echo "0.0.0")"
echo "[bootstrap_cua_driver] Detected cua-driver version: $CUR_VER (minimum $MIN_VERSION)"

if [[ "$FORCE_UPDATE" -eq 1 ]] || version_lt "$CUR_VER" "$MIN_VERSION"; then
  echo "[bootstrap_cua_driver] Checking/applying official cua-driver update..."
  "$LOCAL_BIN" check-update --json >/dev/null 2>&1 || true
  "$LOCAL_BIN" update --apply || true
  "$LOCAL_BIN" --version | head -n 1
fi

# Preserve existing LaunchAgent if already customized; otherwise install clean template
if [[ ! -f "$PLIST_DST" && -f "$PLIST_TMPL" ]]; then
  mkdir -p "$(dirname "$PLIST_DST")" "$HOME/Library/Logs"
  python3 - "$PLIST_TMPL" "$PLIST_DST" "$HOME" "$CUA_MODE" <<'PY'
import sys
from pathlib import Path
tmpl_p, dst_p, home, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
extra = ""
if mode == "unrestricted":
    extra = "\n\t\t<string>--dangerously-bypass-approvals</string>\n\t\t<string>--no-permissions-gate</string>"
text = tmpl_p.read_text(encoding="utf-8")
text = text.replace("{{HOME}}", home).replace("{{CUA_PERMISSION_MODE}}", mode).replace("{{CUA_EXTRA_PLIST_ARGS}}", extra)
dst_p.write_text(text, encoding="utf-8")
PY
  chmod 644 "$PLIST_DST"
  launchctl bootout "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST_DST" >/dev/null 2>&1 || true
  echo "[bootstrap_cua_driver] Installed LaunchAgent ($CUA_MODE mode) at $PLIST_DST."
else
  echo "[bootstrap_cua_driver] Preserving existing LaunchAgent at $PLIST_DST."
fi

"$LOCAL_BIN" permissions status --json 2>/dev/null || true
echo "[bootstrap_cua_driver] Ready."
