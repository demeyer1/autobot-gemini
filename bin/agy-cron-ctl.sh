#!/usr/bin/env bash
# agy-cron-ctl.sh — Autonomous macOS launchd manager for standing Antigravity crons.
# Replaces fragile chat-scoped `schedule(IsDaemon=True)` timers that die on server restarts.

set -euo pipefail

export HOME="${HOME:?HOME environment variable must be set}"
export USER="${USER:-$(id -un)}"
export PATH="$HOME/.local/bin:$HOME/.gemini/antigravity/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
LAUNCH_AGENTS="$HOME/Library/LaunchAgents"
DISPATCHER="$HOME/.local/bin/agy-cron-dispatch.sh"
LOG_ROOT="$HOME/.gemini/antigravity/cron_logs"
PREFIX="${AGY_CRON_PREFIX:-com.autobot.agy-cron.}"
GUI_DOMAIN="gui/$(id -u)"

usage() {
  cat <<'EOF'
Usage: agy-cron-ctl.sh <command> [args]

Commands:
  install --job-id <id> --hour <0-23> --minute <0-59> --prompt-file <abs-path>
          [--weekday <0-6>] [--model <name>] [--timeout <dur>]
          [--workdir <dir>] [--external-lock <path>] [--stop-flag <path>] [--done-glob <glob>]
  status                  List all autonomous agy launchd crons and last run results
  dry-run <job-id>        Run the installed job's dispatcher in --dry-run mode
  disable <job-id>        Unload LaunchAgent and rename plist to .disabled
  enable <job-id>         Restore .disabled plist and bootstrap LaunchAgent
EOF
}

cmd_install() {
  local job_id="" hour="" minute="" weekday="" prompt_file=""
  local model="Gemini 4 Neon (XHigh)" timeout="7200s" workdir=""
  local external_lock="" stop_flag="" done_glob=""

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --job-id)        job_id="$2"; shift 2 ;;
      --hour)          hour="$2"; shift 2 ;;
      --minute)        minute="$2"; shift 2 ;;
      --weekday)       weekday="$2"; shift 2 ;;
      --prompt-file)   prompt_file="$2"; shift 2 ;;
      --model)         model="$2"; shift 2 ;;
      --timeout)       timeout="$2"; shift 2 ;;
      --workdir)       workdir="$2"; shift 2 ;;
      --external-lock) external_lock="$2"; shift 2 ;;
      --stop-flag)     stop_flag="$2"; shift 2 ;;
      --done-glob)     done_glob="$2"; shift 2 ;;
      *)               echo "Unknown option: $1" >&2; exit 2 ;;
    esac
  done

  if [[ -z "$job_id" || -z "$hour" || -z "$minute" || -z "$prompt_file" ]]; then
    echo "Error: --job-id, --hour, --minute, and --prompt-file are required." >&2
    exit 2
  fi
  if [[ ! -r "$prompt_file" ]]; then
    echo "Error: prompt file does not exist or is not readable: $prompt_file" >&2
    exit 2
  fi

  local label="${PREFIX}${job_id}"
  local plist="$LAUNCH_AGENTS/${label}.plist"
  mkdir -p "$LAUNCH_AGENTS" "$LOG_ROOT/$job_id"

  "$PYTHON_BIN" - "$plist" "$label" "$DISPATCHER" "$job_id" "$prompt_file" \
    "$model" "$timeout" "$workdir" "$external_lock" "$stop_flag" "$done_glob" \
    "$hour" "$minute" "$weekday" "$LOG_ROOT/$job_id" <<'PY'
import os, plistlib, pwd, sys

(plist_path, label, dispatcher, job_id, prompt_file, model, timeout,
 workdir, ext_lock, stop_flag, done_glob, hour, minute, weekday, log_dir) = sys.argv[1:]

home_dir = os.environ.get("HOME") or os.path.expanduser("~")
user_name = os.environ.get("USER") or pwd.getpwuid(os.getuid()).pw_name
tz_name = os.environ.get("TZ", "").strip()
if not tz_name and os.path.exists("/etc/localtime"):
    real_lt = os.path.realpath("/etc/localtime")
    if "/zoneinfo/" in real_lt:
        tz_name = real_lt.split("/zoneinfo/", 1)[1]

args = [
    "/bin/bash",
    dispatcher,
    "--job-id", job_id,
    "--prompt-file", prompt_file,
    "--model", model,
    "--timeout", timeout,
]
if workdir:
    args += ["--workdir", workdir]
if ext_lock:
    args += ["--external-lock", ext_lock]
if stop_flag:
    args += ["--stop-flag", stop_flag]
if done_glob:
    args += ["--done-glob", done_glob]

cal = {"Hour": int(hour), "Minute": int(minute)}
if weekday != "":
    cal["Weekday"] = int(weekday)

env_vars = {
    "HOME": home_dir,
    "USER": user_name,
    "PATH": f"{home_dir}/.local/bin:{home_dir}/.gemini/antigravity/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
}
if tz_name:
    env_vars["TZ"] = tz_name

data = {
    "Label": label,
    "ProgramArguments": args,
    "StartCalendarInterval": cal,
    "ProcessType": "Interactive",
    "RunAtLoad": False,
    "Umask": 63,
    "WorkingDirectory": workdir if workdir else home_dir,
    "StandardOutPath": f"{log_dir}/launchd.stdout.log",
    "StandardErrorPath": f"{log_dir}/launchd.stderr.log",
    "EnvironmentVariables": env_vars,
}

with open(plist_path, "wb") as f:
    plistlib.dump(data, f, sort_keys=True)
PY

  plutil -lint "$plist"
  launchctl bootout "$GUI_DOMAIN/$label" >/dev/null 2>&1 || true
  launchctl bootstrap "$GUI_DOMAIN" "$plist"
  echo "Installed & loaded $label -> $plist"
}

cmd_disable() {
  local job_id="${1:?job-id required}"
  local label="${PREFIX}${job_id}"
  local plist="$LAUNCH_AGENTS/${label}.plist"
  launchctl bootout "$GUI_DOMAIN/$label" >/dev/null 2>&1 || true
  if [[ -f "$plist" ]]; then
    mv -f "$plist" "${plist}.disabled"
    echo "Disabled $label (moved to ${plist}.disabled)"
  else
    echo "No active plist found at $plist"
  fi
}

cmd_enable() {
  local job_id="${1:?job-id required}"
  local label="${PREFIX}${job_id}"
  local plist="$LAUNCH_AGENTS/${label}.plist"
  if [[ -f "${plist}.disabled" ]]; then
    mv -f "${plist}.disabled" "$plist"
  fi
  if [[ ! -f "$plist" ]]; then
    echo "Error: plist not found: $plist" >&2
    exit 1
  fi
  plutil -lint "$plist"
  launchctl bootout "$GUI_DOMAIN/$label" >/dev/null 2>&1 || true
  launchctl bootstrap "$GUI_DOMAIN" "$plist"
  echo "Enabled & loaded $label"
}

cmd_dry_run() {
  local job_id="${1:?job-id required}"
  local label="${PREFIX}${job_id}"
  local plist="$LAUNCH_AGENTS/${label}.plist"
  if [[ ! -f "$plist" ]]; then
    echo "Error: plist not found: $plist" >&2
    exit 1
  fi
  "$PYTHON_BIN" - "$plist" <<'PY'
import plistlib, subprocess, sys
with open(sys.argv[1], "rb") as f:
    d = plistlib.load(f)
args = list(d["ProgramArguments"]) + ["--dry-run"]
env = dict(d.get("EnvironmentVariables", {}))
res = subprocess.run(args, env=env)
sys.exit(res.returncode)
PY
}

cmd_status() {
  "$PYTHON_BIN" - "$LAUNCH_AGENTS" "$PREFIX" "$LOG_ROOT" "$GUI_DOMAIN" <<'PY'
import glob, json, os, plistlib, subprocess, sys

launch_dir, prefix, log_root, domain = sys.argv[1:]
plists = sorted(glob.glob(os.path.join(launch_dir, f"{prefix}*.plist*")))
if not plists:
    print("No autonomous agy launchd crons installed.")
    sys.exit(0)

for p in plists:
    disabled = p.endswith(".disabled")
    with open(p, "rb") as f:
        d = plistlib.load(f)
    label = d["Label"]
    job_id = label[len(prefix):]
    cal = d.get("StartCalendarInterval", {})
    sched = f"{cal.get('Hour', 0):02d}:{cal.get('Minute', 0):02d} local"
    if "Weekday" in cal:
        sched += f" (weekday={cal['Weekday']})"
    loaded = "DISABLED"
    if not disabled:
        r = subprocess.run(["launchctl", "print", f"{domain}/{label}"], capture_output=True, text=True)
        loaded = "LOADED" if r.returncode == 0 else "NOT_LOADED"
    latest = os.path.join(log_root, job_id, "latest.json")
    last_info = "never run yet"
    if os.path.exists(latest):
        try:
            with open(latest, encoding="utf-8") as lf:
                j = json.load(lf)
            last_info = f"status={j.get('status')} cid={j.get('conversation_id','')[:8]} dur={j.get('duration_seconds',0):.0f}s"
        except Exception:
            last_info = f"log={os.path.realpath(latest)}"
    print(f"- {job_id} | {loaded} | {sched} | {last_info}")

fail_log = os.path.join(log_root, "FAILURES.log")
if os.path.exists(fail_log):
    with open(fail_log, encoding="utf-8") as ff:
        lines = ff.read().splitlines()[-5:]
    if lines:
        print("\nRecent failures:")
        for line in lines:
            print(" ", line)
PY
}

SUBCMD="${1:-}"
shift || true
case "$SUBCMD" in
  install) cmd_install "$@" ;;
  status)  cmd_status "$@" ;;
  dry-run) cmd_dry_run "$@" ;;
  disable) cmd_disable "$@" ;;
  enable)  cmd_enable "$@" ;;
  *)       usage; exit 2 ;;
esac
