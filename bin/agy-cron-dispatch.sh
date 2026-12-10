#!/usr/bin/env bash
# agy-cron-dispatch.sh — Restart-proof autonomous Antigravity cron dispatcher for macOS launchd.
# Runs a fresh, clean-context `agy -p` Ultra ($0 API) session with MAINTENANCE.lock deferral,
# atomic locking, same-day idempotency, structured JSONL telemetry, and failure alerting.

set -euo pipefail

export HOME="${HOME:?HOME environment variable must be set}"
export USER="${USER:-$(id -un)}"
export PATH="$HOME/.local/bin:$HOME/.gemini/antigravity/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

AGY_BIN="${AGY_BIN:-$(command -v agy || echo /opt/homebrew/bin/agy)}"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || echo /usr/bin/python3)}"
LOG_ROOT="$HOME/.gemini/antigravity/cron_logs"
STATE_ROOT="$HOME/.gemini/antigravity/cron_state"

JOB_ID=""
PROMPT_FILE=""
MODEL="Gemini 4 Neon (XHigh)"
TIMEOUT="7200s"
WORKDIR=""
EXTERNAL_LOCK=""
STOP_FLAG=""
DONE_GLOB=""
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: agy-cron-dispatch.sh --job-id <id> --prompt-file <path> [options]
  --model <name>          Model display name (default: "Gemini 4 Neon (XHigh)")
  --timeout <dur>         agy --print-timeout value (default: "7200s")
  --workdir <dir>         Optional workspace directory (--add-dir + cwd)
  --external-lock <path>  Optional existing PID/JSON lockfile to respect
  --stop-flag <path>      Optional sentinel file; if present, skip run cleanly
  --done-glob <pattern>   Optional glob (supports {DATE} -> YYYY-MM-DD); skip if already matched
  --dry-run               Validate config, locks, and binaries without executing agy
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --job-id)        JOB_ID="$2"; shift 2 ;;
    --prompt-file)   PROMPT_FILE="$2"; shift 2 ;;
    --model)         MODEL="$2"; shift 2 ;;
    --timeout)       TIMEOUT="$2"; shift 2 ;;
    --workdir)       WORKDIR="$2"; shift 2 ;;
    --external-lock) EXTERNAL_LOCK="$2"; shift 2 ;;
    --stop-flag)     STOP_FLAG="$2"; shift 2 ;;
    --done-glob)     DONE_GLOB="$2"; shift 2 ;;
    --dry-run)       DRY_RUN=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               echo "Unknown arg: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ -z "$JOB_ID" || -z "$PROMPT_FILE" ]]; then
  echo "Error: --job-id and --prompt-file are required." >&2
  usage
  exit 2
fi

if [[ ! -x "$AGY_BIN" ]]; then
  echo "Error: agy binary not found or not executable at $AGY_BIN" >&2
  exit 127
fi

if [[ ! -r "$PROMPT_FILE" ]]; then
  echo "Error: prompt file not readable: $PROMPT_FILE" >&2
  exit 2
fi

mkdir -p "$LOG_ROOT/$JOB_ID" "$STATE_ROOT"

TODAY="$(date +%Y-%m-%d)"
STAMP="$(date +%Y-%m-%d_%H%M%S)"
STARTED_ISO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
RUN_JSON="$LOG_ROOT/$JOB_ID/${STAMP}.json"
RUN_ERR="$LOG_ROOT/$JOB_ID/${STAMP}.stderr.log"
HISTORY_JSONL="$LOG_ROOT/history.jsonl"
FAILURES_LOG="$LOG_ROOT/FAILURES.log"
LOCK_DIR="$STATE_ROOT/${JOB_ID}.lock.d"

record_history() {
  local status="$1"
  local detail="$2"
  local cid="${3:-}"
  local dur="${4:-0}"
  local turns="${5:-0}"
  local tokens="${6:-0}"
  "$PYTHON_BIN" - "$HISTORY_JSONL" "$JOB_ID" "$STARTED_ISO" "$status" "$detail" "$cid" "$dur" "$turns" "$tokens" "$RUN_JSON" <<'PY'
import datetime, json, sys
hist, job_id, started, status, detail, cid, dur, turns, tokens, run_json = sys.argv[1:]
rec = {
    "job_id": job_id,
    "started_at": started,
    "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "status": status,
    "detail": detail,
    "conversation_id": cid,
    "duration_seconds": float(dur) if dur else 0.0,
    "num_turns": int(turns) if turns else 0,
    "total_tokens": int(tokens) if tokens else 0,
    "log_file": run_json,
}
with open(hist, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec) + "\n")
PY
}

notify_failure() {
  local msg="$1"
  printf '[%s] job=%s %s\n' "$STARTED_ISO" "$JOB_ID" "$msg" >> "$FAILURES_LOG"
  /usr/bin/osascript -e "display notification \"${msg//\"/\'}\" with title \"Antigravity Cron Failed: $JOB_ID\"" >/dev/null 2>&1 || true
}

# 0. Global maintenance-window wait loop (bounded 180s defer, auto-ignores stale >600s or dead-PID locks)
MAINT_LOCK="$STATE_ROOT/MAINTENANCE.lock"
if [[ -f "$MAINT_LOCK" && "$DRY_RUN" -eq 0 ]]; then
  MAINT_DEADLINE=$(( $(date +%s) + 180 ))
  while [[ -f "$MAINT_LOCK" ]]; do
    MAINT_ACTIVE="$("$PYTHON_BIN" - "$MAINT_LOCK" <<'PY'
import json, os, sys, time
p = sys.argv[1]
try:
    st = os.stat(p)
    if time.time() - st.st_mtime > 600:
        print("0"); sys.exit(0)
    with open(p, encoding="utf-8", errors="ignore") as fh:
        raw = fh.read().strip()
    if raw.startswith("{"):
        d = json.loads(raw)
        exp = float(d.get("expires_epoch") or 0)
        if exp > 0 and time.time() > exp:
            print("0"); sys.exit(0)
        pid = int(d.get("pid") or 0)
        if pid > 0:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                print("0"); sys.exit(0)
            except PermissionError:
                pass
    print("1")
except Exception:
    print("0")
PY
)"
    [[ "$MAINT_ACTIVE" == "1" ]] || break
    if (( $(date +%s) >= MAINT_DEADLINE )); then
      echo "[$STAMP] job=$JOB_ID MAINTENANCE_WAIT_EXPIRED (continuing after 180s)"
      break
    fi
    sleep 5
  done
fi

# 1. Stop-flag check (self-completed jobs)
if [[ -n "$STOP_FLAG" && -e "$STOP_FLAG" ]]; then
  echo "[$STAMP] job=$JOB_ID SKIPPED_COMPLETED (stop flag present: $STOP_FLAG)"
  if [[ "$DRY_RUN" -eq 0 ]]; then
    record_history "SKIPPED_COMPLETED" "stop flag present: $STOP_FLAG"
  fi
  exit 0
fi

# 2. Same-day completion marker check (prevents duplicate same-day runs)
if [[ -n "$DONE_GLOB" ]]; then
  RESOLVED_GLOB="${DONE_GLOB//\{DATE\}/$TODAY}"
  MATCHED_DONE="$(compgen -G "$RESOLVED_GLOB" 2>/dev/null | head -n 1 || true)"
  if [[ -n "$MATCHED_DONE" ]]; then
    echo "[$STAMP] job=$JOB_ID SKIPPED_ALREADY_DONE_TODAY ($MATCHED_DONE)"
    if [[ "$DRY_RUN" -eq 0 ]]; then
      record_history "SKIPPED_ALREADY_DONE_TODAY" "$MATCHED_DONE"
    fi
    exit 0
  fi
fi

# 3. External lockfile check (supports plain PID or JSON {"pid": N})
if [[ -n "$EXTERNAL_LOCK" && -f "$EXTERNAL_LOCK" ]]; then
  EXT_PID="$("$PYTHON_BIN" - "$EXTERNAL_LOCK" <<'PY'
import json, re, sys
p = sys.argv[1]
try:
    with open(p, encoding="utf-8", errors="ignore") as fh:
        txt = fh.read().strip()
except Exception:
    sys.exit(0)
if not txt:
    sys.exit(0)
try:
    obj = json.loads(txt)
    if isinstance(obj, dict) and obj.get("pid"):
        print(int(obj["pid"]))
        sys.exit(0)
except Exception:
    pass
m = re.search(r"\b(\d{2,7})\b", txt)
if m:
    print(m.group(1))
PY
)"
  if [[ -n "$EXT_PID" ]] && kill -0 "$EXT_PID" 2>/dev/null; then
    echo "[$STAMP] job=$JOB_ID SKIPPED_EXTERNAL_LOCK (pid=$EXT_PID in $EXTERNAL_LOCK)"
    if [[ "$DRY_RUN" -eq 0 ]]; then
      record_history "SKIPPED_EXTERNAL_LOCK" "pid=$EXT_PID in $EXTERNAL_LOCK"
    fi
    exit 0
  fi
fi

# 4. Dry-run exit before acquiring lock or invoking agy
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "DRY_RUN OK:"
  echo "  job_id:        $JOB_ID"
  echo "  prompt_file:   $PROMPT_FILE ($(wc -c < "$PROMPT_FILE" | tr -d ' ') bytes)"
  echo "  model:         $MODEL"
  echo "  timeout:       $TIMEOUT"
  echo "  workdir:       ${WORKDIR:-<none>}"
  echo "  external_lock: ${EXTERNAL_LOCK:-<none>}"
  echo "  stop_flag:     ${STOP_FLAG:-<none>}"
  echo "  done_glob:     ${DONE_GLOB:-<none>} (today=$TODAY)"
  echo "  agy_version:   $("$AGY_BIN" --version 2>&1 || true)"
  exit 0
fi

# 5. Atomic per-job lock with stale-PID recovery
acquire_lock() {
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" > "$LOCK_DIR/pid"
    return 0
  fi
  local old_pid=""
  [[ -f "$LOCK_DIR/pid" ]] && old_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
  if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
    echo "[$STAMP] job=$JOB_ID SKIPPED_LOCKED (pid=$old_pid)"
    record_history "SKIPPED_LOCKED" "pid=$old_pid"
    exit 0
  fi
  rm -rf "$LOCK_DIR"
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" > "$LOCK_DIR/pid"
    return 0
  fi
  echo "[$STAMP] job=$JOB_ID SKIPPED_LOCK_RACE"
  record_history "SKIPPED_LOCK_RACE" "concurrent lock contention"
  exit 0
}

acquire_lock
trap 'rm -rf "$LOCK_DIR"' EXIT

PROMPT_TEXT="$(cat "$PROMPT_FILE")"

CMD=(
  "$AGY_BIN"
  -p "$PROMPT_TEXT"
  --model "$MODEL"
  --dangerously-skip-permissions
  --output-format json
  --print-timeout "$TIMEOUT"
)

if [[ -n "$WORKDIR" && -d "$WORKDIR" ]]; then
  cd "$WORKDIR"
  CMD+=(--add-dir "$WORKDIR")
fi

echo "[$STAMP] job=$JOB_ID STARTING model='$MODEL' timeout='$TIMEOUT' workdir='${WORKDIR:-none}'"

set +e
"${CMD[@]}" > "$RUN_JSON" 2> "$RUN_ERR"
AGY_RC=$?
set -e

ln -sfn "$RUN_JSON" "$LOG_ROOT/$JOB_ID/latest.json"

PARSED="$("$PYTHON_BIN" - "$RUN_JSON" "$AGY_RC" <<'PY'
import json, sys
path, rc = sys.argv[1], int(sys.argv[2])
try:
    with open(path, encoding="utf-8", errors="ignore") as fh:
        raw = fh.read().strip()
    obj = None
    try:
        obj = json.loads(raw)
    except Exception:
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    obj = json.loads(line)
                    break
                except Exception:
                    pass
    if not isinstance(obj, dict):
        raise ValueError("unparseable JSON output")
    status = obj.get("status") or ("SUCCESS" if rc == 0 else "ERROR")
    cid = obj.get("conversation_id") or ""
    dur = obj.get("duration_seconds") or 0
    turns = obj.get("num_turns") or 0
    tok = (obj.get("usage") or {}).get("total_tokens") or 0
    err = (obj.get("error") or "").replace("\n", " ")[:300]
    print(f"{status}\t{cid}\t{dur}\t{turns}\t{tok}\t{err}")
except Exception as e:
    print(f"ERROR\t\t0\t0\t0\texit={rc} parse_err={e}")
PY
)"

IFS=$'\t' read -r STATUS CID DUR TURNS TOK ERR <<< "$PARSED"

if [[ "$AGY_RC" -eq 0 && "$STATUS" == "SUCCESS" ]]; then
  record_history "SUCCESS" "ok" "$CID" "$DUR" "$TURNS" "$TOK"
  echo "[$STAMP] job=$JOB_ID SUCCESS cid=$CID dur=${DUR}s turns=$TURNS tok=$TOK"
  exit 0
else
  DETAIL="rc=${AGY_RC} status=${STATUS} err=${ERR:-see $RUN_ERR}"
  record_history "FAILED" "$DETAIL" "$CID" "$DUR" "$TURNS" "$TOK"
  notify_failure "$DETAIL"
  echo "[$STAMP] job=$JOB_ID FAILED $DETAIL" >&2
  exit 1
fi
