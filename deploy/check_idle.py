#!/usr/bin/env python3
"""Portable 5-source non-disruptive idle gate checker for Antigravity stack upgrades.

Checks strictly via documented local paths under Path.home():
  1. Read-only SQLite ~/.gemini/antigravity/conversation_summaries.db
  2. Documented ConversationService/ListConversations HTTP endpoint (when env vars exist)
  3. Live ~/.gemini/config/mcp_servers/api-brain-mcp/jobs/*.json (running jobs with live PIDs)
  4. Active headless `agy` CLI processes & cron lock directories
  5. Scheduled LaunchAgent cron proximity (±2 min guard window in local time)
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path


def _pid_alive(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def check_sqlite_conversations(home: Path, self_cid: str) -> list[dict]:
    db = home / ".gemini" / "antigravity" / "conversation_summaries.db"
    if not db.exists():
        return []
    active = []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = con.execute(
            """
            SELECT conversation_id, title, status, not_fully_idle, parent_conversation_id, nesting_depth, last_modified_time
            FROM conversation_summaries
            WHERE (status != 'CASCADE_RUN_STATUS_IDLE' OR not_fully_idle != 0)
              AND killed = 0
            ORDER BY last_modified_time DESC
            """
        ).fetchall()
        for cid, title, status, nfi, parent, depth, lmt in rows:
            if self_cid and (cid == self_cid or parent == self_cid):
                continue
            active.append({
                "source": "sqlite",
                "conversation_id": cid,
                "title": (title or "")[:60],
                "status": status,
                "not_fully_idle": bool(nfi),
                "parent_conversation_id": parent or "",
                "nesting_depth": depth,
                "last_modified_time": str(lmt),
            })
    finally:
        con.close()
    return active


def check_conversation_service(self_cid: str) -> list[dict]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        return []
    active = []
    try:
        req = urllib.request.Request(
            f"http://{addr}/product.v1.ConversationService/ListConversations",
            data=json.dumps({"pageSize": 50}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for conv in data.get("conversations", []):
            cid = conv.get("conversationId") or conv.get("id") or ""
            state = conv.get("state") or {}
            run_state = state.get("runState") or conv.get("runState") or ""
            if self_cid and cid == self_cid:
                continue
            if run_state and run_state != "RUN_STATE_IDLE":
                active.append({
                    "source": "conversation_service",
                    "conversation_id": cid,
                    "title": (conv.get("title") or state.get("summary") or "")[:60],
                    "run_state": run_state,
                })
    except Exception as exc:
        return [{"source": "conversation_service_note", "warning": str(exc)[:120]}]
    return active


def check_live_api_brain_jobs(home: Path) -> list[dict]:
    jobs_dir = home / ".gemini" / "config" / "mcp_servers" / "api-brain-mcp" / "jobs"
    if not jobs_dir.exists():
        return []
    active = []
    for jp in sorted(jobs_dir.glob("*.json")):
        try:
            d = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("status") == "running":
            pid = int(d.get("pid") or 0)
            if pid == 0 or _pid_alive(pid):
                active.append({
                    "source": "api_brain_job_file",
                    "job_id": d.get("job_id") or jp.stem,
                    "pid": pid,
                    "model": d.get("model") or "",
                })
    return active


def check_agy_and_cron_locks(home: Path) -> list[dict]:
    active = []
    agy_bin = shutil.which("agy") or "/opt/homebrew/bin/agy"
    res = subprocess.run(["pgrep", "-fl", agy_bin], capture_output=True, text=True, check=False)
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if line:
            active.append({"source": "agy_cli", "proc": line[:120]})

    cron_dir = home / ".gemini" / "antigravity" / "cron_state"
    if cron_dir.exists():
        for lock_dir in cron_dir.glob("*.lock.d"):
            pid_file = lock_dir / "pid"
            if pid_file.exists():
                try:
                    pid = int(pid_file.read_text(encoding="utf-8").strip())
                    if _pid_alive(pid):
                        active.append({"source": "cron_lock", "lock": lock_dir.name, "pid": pid})
                except Exception:
                    pass
    return active


def check_cron_tick_proximity(home: Path) -> list[dict]:
    la_dir = home / "Library" / "LaunchAgents"
    if not la_dir.exists():
        return []
    close = []
    now = datetime.datetime.now()
    now_wd = (now.weekday() + 1) % 7
    for plist_path in sorted(la_dir.glob("*.plist")):
        name = plist_path.name
        if "agy-cron" not in name and "antigravity" not in name:
            continue
        try:
            pl = plistlib.loads(plist_path.read_bytes())
        except Exception:
            continue
        if pl.get("Disabled"):
            continue
        cal = pl.get("StartCalendarInterval")
        if not cal:
            continue
        intervals = cal if isinstance(cal, list) else [cal]
        for iv in intervals:
            if not isinstance(iv, dict):
                continue
            wd = iv.get("Weekday")
            if wd is not None and (wd % 7) != now_wd:
                continue
            hr = int(iv.get("Hour", now.hour))
            mn = int(iv.get("Minute", 0))
            target = now.replace(hour=hr, minute=mn, second=0, microsecond=0)
            delta = abs((target - now).total_seconds())
            if delta <= 125:
                close.append({
                    "source": "cron_proximity",
                    "plist": name,
                    "scheduled": f"{hr:02d}:{mn:02d}",
                    "delta_sec": round(delta, 1),
                })
    return close


def main() -> int:
    ap = argparse.ArgumentParser(description="5-source non-disruptive idle checker for Antigravity upgrades")
    ap.add_argument("--self-cid", default=os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""), help="Current conversation ID to exclude")
    args = ap.parse_args()

    home = Path.home()
    blockers = []
    notes = []

    blockers.extend(check_sqlite_conversations(home, args.self_cid))
    for item in check_conversation_service(args.self_cid):
        if item.get("source") == "conversation_service_note":
            notes.append(item)
        else:
            blockers.append(item)
    blockers.extend(check_live_api_brain_jobs(home))
    blockers.extend(check_agy_and_cron_locks(home))
    blockers.extend(check_cron_tick_proximity(home))

    out = {
        "idle_ok": len(blockers) == 0,
        "checked_at_local": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "blocker_count": len(blockers),
        "blockers": blockers,
        "notes": notes,
    }
    print(json.dumps(out, indent=2))
    return 0 if out["idle_ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
