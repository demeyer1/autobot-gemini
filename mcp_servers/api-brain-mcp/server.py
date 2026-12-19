#!/usr/bin/env python3
"""Stdio MCP Server exposing the Unthrottled Raw Gemini API Brain (`Neon XHigh` & `Carbon High`).

Tools:
  1. api_brain_run         - Run a full, plan, or verify task synchronously on raw Gemini 4 Neon XHigh or Carbon High
  2. api_brain_start       - Start a non-blocking async API Brain job and return job_id immediately
  3. api_brain_poll        - Long-poll a running job for live turn/tool/cost telemetry or final result
  4. api_brain_cancel      - Cooperatively cancel a running job (kills child process groups, saves resumable checkpoint at $0)
  5. api_brain_session_pin - Pin or clear session-sticky API model/mode/tier for a conversation_id
  6. api_brain_turn_stats  - Return exact end-of-turn usage footer (API + Ultra tokens, scoped by conversation_id)
  7. api_brain_status      - Inspect today's spend vs. global daily limit, active tier, active jobs, version, and session pin
  8. api_brain_set_budget  - Adjust global daily limit, flex throttle %, or add a temporary today-only bump
  9. api_brain_ping        - Minimal low-cost live verification ping against Raw Paid Gemini API
"""

from __future__ import annotations

import atexit
import hashlib
import importlib.metadata
import json
import math
import os
import signal
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]

from google import genai
from google.genai import types

import engine as _engine_mod
import ledger as _ledger_mod
import telemetry as _telemetry_mod
import tools_local as _tools_local_mod
from engine import (
    DEFAULT_CHECKPOINTS_DIR,
    MAX_MAX_OUTPUT_TOKENS,
    MIN_MAX_OUTPUT_TOKENS,
    _is_transient_api_error,
    _validate_task_id,
    extract_visible_text,
    format_telemetry_footer,
    normalize_mode,
    run_api_brain_task,
)
from ledger import (
    SpendLedger,
    compute_turn_cost_usd,
    default_state_dir,
    get_api_key,
    normalize_service_tier,
    resolve_model_profile,
)
from telemetry import compute_turn_stats

SERVER_VERSION = "2.4.0"
DEFAULT_JOBS_DIR = default_state_dir() / "jobs"
DEFAULT_MAINTENANCE_LOCK = default_state_dir() / "maintenance.lock"
MAINTENANCE_LOCK_MAX_AGE_SEC = 600.0
PING_HTTP_TIMEOUT_MS = 60_000
MAX_SYNC_RUN_WALL_SEC = 1800
JOB_RETENTION_SEC = 48 * 3600

LOADED_TOOLS = (
    "api_brain_run",
    "api_brain_start",
    "api_brain_poll",
    "api_brain_cancel",
    "api_brain_session_pin",
    "api_brain_turn_stats",
    "api_brain_status",
    "api_brain_set_budget",
    "api_brain_ping",
)

_SERVER_STARTED_AT_UTC = datetime.now(timezone.utc).isoformat()
try:
    _GOOGLE_GENAI_VERSION = importlib.metadata.version("google-genai")
except Exception:
    _GOOGLE_GENAI_VERSION = "unknown"

_TRACKED_MODULES = (
    ("server", sys.modules[__name__]),
    ("ledger", _ledger_mod),
    ("tools_local", _tools_local_mod),
    ("telemetry", _telemetry_mod),
    ("engine", _engine_mod),
)


def _sha256_file(path: Path) -> str:
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _capture_loaded_module_hashes() -> dict[str, tuple[Path, str]]:
    out: dict[str, tuple[Path, str]] = {}
    for name, mod in _TRACKED_MODULES:
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            continue
        p = Path(mod_file).resolve()
        out[name] = (p, _sha256_file(p))
    return out


_STARTUP_MODULE_HASHES: dict[str, tuple[Path, str]] = _capture_loaded_module_hashes()


def _check_code_staleness() -> tuple[bool, list[str]]:
    stale: list[str] = []
    for name, (path, startup_hash) in _STARTUP_MODULE_HASHES.items():
        if _sha256_file(path) != startup_hash:
            stale.append(path.name)
    return (bool(stale), stale)


def _is_maintenance_active() -> tuple[bool, str]:
    lock_env = os.environ.get("API_BRAIN_MAINTENANCE_FILE")
    lock_path = Path(lock_env).expanduser() if lock_env else DEFAULT_MAINTENANCE_LOCK
    if not lock_path.exists():
        return (False, "")
    try:
        st = lock_path.stat()
        age = time.time() - st.st_mtime
        if age > MAINTENANCE_LOCK_MAX_AGE_SEC:
            return (False, "")
        raw = lock_path.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.startswith("{"):
            meta = json.loads(raw)
            exp = float(meta.get("expires_epoch") or 0)
            if exp > 0 and time.time() > exp:
                return (False, "")
            holder_pid = int(meta.get("pid") or 0)
            if holder_pid > 0 and not _pid_is_alive(holder_pid):
                return (False, "")
            return (True, str(meta.get("reason") or lock_path.name)[:200])
        return (True, (raw or lock_path.name)[:200])
    except Exception:
        return (False, "")


def _maintenance_block_response() -> dict[str, Any] | None:
    active, reason = _is_maintenance_active()
    if active:
        return {
            "status": "maintenance_in_progress",
            "stop_reason": "maintenance_in_progress",
            "error": (
                f"api-brain is briefly paused for deployment maintenance ({reason}). "
                "Wait 5-10 seconds and retry cleanly."
            ),
        }
    return None


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@dataclass
class JobRecord:
    job_id: str
    task_id: str
    mode: str
    model: str
    requested_service_tier: str
    workspace: str
    conversation_id: str
    status: str = "running"
    phase: str = "starting"
    current_turn: int = 0
    active_service_tier: str = "auto"
    flex_upgraded_to_standard: bool = False
    tool_calls_so_far: int = 0
    last_tool: str = ""
    attempt: int = 1
    chunks_received: int = 0
    thought_chars: int = 0
    output_chars: int = 0
    last_chunk_at_utc: str = ""
    last_error: str = ""
    cost_so_far_usd: float = 0.0
    tokens_so_far: dict[str, int] = field(
        default_factory=lambda: {
            "uncached_input": 0,
            "cached_input": 0,
            "thinking": 0,
            "visible_output": 0,
        }
    )
    started_mono: float = field(default_factory=time.monotonic)
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    pid: int = field(default_factory=os.getpid)
    recent_events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=15))
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    thread: threading.Thread | None = None

    def progress_snapshot(self) -> dict[str, Any]:
        snap: dict[str, Any] = {
            "status": self.status,
            "job_id": self.job_id,
            "task_id": self.task_id,
            "mode": self.mode,
            "model": self.model,
            "requested_service_tier": self.requested_service_tier,
            "active_service_tier": self.active_service_tier,
            "flex_upgraded_to_standard": self.flex_upgraded_to_standard,
            "phase": self.phase,
            "current_turn": self.current_turn,
            "tool_calls_so_far": self.tool_calls_so_far,
            "last_tool": self.last_tool,
            "attempt": self.attempt,
            "chunks_received": self.chunks_received,
            "thought_chars": self.thought_chars,
            "output_chars": self.output_chars,
            "last_chunk_at_utc": self.last_chunk_at_utc,
            "cost_so_far_usd": round(self.cost_so_far_usd, 4),
            "tokens_so_far": dict(self.tokens_so_far),
            "elapsed_sec": round(max(0.0, time.monotonic() - self.started_mono), 1),
            "started_at_utc": self.started_at_utc,
            "updated_at_utc": self.updated_at_utc,
            "pid": self.pid,
            "recent_events": list(self.recent_events),
        }
        if self.last_error:
            snap["last_error"] = self.last_error
        return snap


class JobManager:
    def __init__(self, jobs_dir: Path | str | None = None, checkpoints_dir: Path | str | None = None) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._jobs_dir = Path(jobs_dir) if jobs_dir else DEFAULT_JOBS_DIR
        self._checkpoints_dir = Path(checkpoints_dir) if checkpoints_dir else DEFAULT_CHECKPOINTS_DIR

    def _resolve_jobs_dir(self) -> Path:
        env_dir = os.environ.get("API_BRAIN_JOBS_DIR")
        return Path(env_dir).expanduser() if env_dir else self._jobs_dir

    def _resolve_checkpoints_dir(self) -> Path:
        env_dir = os.environ.get("API_BRAIN_CHECKPOINTS_DIR")
        return Path(env_dir).expanduser() if env_dir else self._checkpoints_dir

    def _archive_prior_job_if_needed(self, job_id: str) -> Path | None:
        """Atomically archive a finished/stopped prior `jobs/<job_id>.json` to `jobs/<job_id>.seg<N>.json` before resume overwrites it."""
        try:
            jdir = self._resolve_jobs_dir()
            target = jdir / f"{job_id}.json"
            if not target.exists() or not target.is_file():
                return None
            raw_bytes = target.read_bytes()
            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except Exception:
                data = {}
            if isinstance(data, dict) and data.get("status") == "running":
                rec_pid = int(data.get("pid") or 0)
                if rec_pid <= 0 or _pid_is_alive(rec_pid):
                    return None
            seg_n = 1
            while (jdir / f"{job_id}.seg{seg_n}.json").exists():
                seg_n += 1
            archive_path = jdir / f"{job_id}.seg{seg_n}.json"
            tmp = jdir / f".{job_id}.seg{seg_n}.{uuid.uuid4().hex[:6]}.tmp"
            tmp.write_bytes(raw_bytes)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, archive_path)
            try:
                os.chmod(archive_path, 0o600)
            except OSError:
                pass
            return archive_path
        except Exception:
            return None

    def _persist_job(self, job_id: str, payload: dict[str, Any]) -> None:
        try:
            jdir = self._resolve_jobs_dir()
            jdir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(jdir, 0o700)
            except OSError:
                pass
            target = jdir / f"{job_id}.json"
            tmp = jdir / f".{job_id}.{uuid.uuid4().hex[:6]}.tmp"
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, target)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        except Exception:
            pass

    def prune_old_jobs(self, max_age_sec: float = JOB_RETENTION_SEC) -> int:
        removed = 0
        jdir = self._resolve_jobs_dir()
        if not jdir.is_dir():
            return 0
        cutoff = time.time() - max_age_sec
        for p in jdir.glob("*.json"):
            try:
                if p.stat().st_mtime >= cutoff:
                    continue
                data = json.loads(p.read_text(encoding="utf-8"))
                if data.get("status") != "running" or not _pid_is_alive(int(data.get("pid") or 0)):
                    p.unlink(missing_ok=True)
                    removed += 1
            except Exception:
                continue
        return removed

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for rec in self._jobs.values() if not rec.done_event.is_set())

    def list_active_summaries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "job_id": rec.job_id,
                    "mode": rec.mode,
                    "model": rec.model,
                    "phase": rec.phase,
                    "current_turn": rec.current_turn,
                    "active_service_tier": rec.active_service_tier,
                    "cost_so_far_usd": round(rec.cost_so_far_usd, 4),
                    "elapsed_sec": round(max(0.0, time.monotonic() - rec.started_mono), 1),
                }
                for rec in self._jobs.values()
                if not rec.done_event.is_set()
            ]

    def start_job(
        self,
        *,
        task: str = "",
        model: str = "neon_xhigh",
        workspace: str = "",
        attachment_paths: list[str] | None = None,
        mode: str = "full",
        service_tier: str = "auto",
        task_budget_usd: float = 10.00,
        max_wall_sec: int | None = None,
        max_turns: int = 450,
        max_output_tokens: int | None = None,
        disable_tools: bool = False,
        concise: bool = False,
        resume_task_id: str = "",
        conversation_id: str = "",
        runner: Any | None = None,
    ) -> dict[str, Any]:
        # Validate upfront before spawning background thread so caller gets instant error feedback
        profile = resolve_model_profile(model)
        norm_mode = normalize_mode(mode)
        norm_tier = normalize_service_tier(service_tier)
        budget_val = float(task_budget_usd)
        if not math.isfinite(budget_val) or budget_val <= 0:
            raise ValueError("task_budget_usd must be a finite number > 0.")
        if max_wall_sec is not None:
            wall_val = float(max_wall_sec)
            if not math.isfinite(wall_val) or wall_val <= 0:
                raise ValueError("max_wall_sec must be a finite number > 0.")
        validated_max_out: int | None = None
        if max_output_tokens is not None:
            if isinstance(max_output_tokens, bool):
                raise ValueError(
                    f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
                )
            try:
                mot_int = int(max_output_tokens)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
                ) from exc
            if mot_int < MIN_MAX_OUTPUT_TOKENS or mot_int > MAX_MAX_OUTPUT_TOKENS:
                raise ValueError(
                    f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
                )
            validated_max_out = mot_int

        resumed_tid = ""
        if resume_task_id and resume_task_id.strip():
            resumed_tid = _validate_task_id(resume_task_id)
        elif not (task or "").strip():
            raise ValueError("Either 'task' or 'resume_task_id' must be provided.")

        job_id = resumed_tid or uuid.uuid4().hex[:12]
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing is not None and not existing.done_event.is_set():
                return {
                    "status": "already_running",
                    "job_id": job_id,
                    "task_id": job_id,
                    "progress": existing.progress_snapshot(),
                }
            if resumed_tid:
                self._archive_prior_job_if_needed(job_id)
            rec = JobRecord(
                job_id=job_id,
                task_id=job_id,
                mode=norm_mode,
                model=profile["label"],
                requested_service_tier=norm_tier,
                workspace=workspace,
                conversation_id=conversation_id,
                active_service_tier=norm_tier,
            )
            self._jobs[job_id] = rec
            self._persist_job(job_id, rec.progress_snapshot())

        run_fn = runner or run_api_brain_task

        def _on_progress(ev: dict[str, Any]) -> None:
            with self._lock:
                rec.phase = str(ev.get("phase") or rec.phase)
                if "turn" in ev:
                    rec.current_turn = int(ev["turn"])
                elif "turns_run" in ev:
                    rec.current_turn = max(rec.current_turn, int(ev["turns_run"]))
                if ev.get("active_service_tier"):
                    rec.active_service_tier = str(ev["active_service_tier"])
                if "flex_upgraded_to_standard" in ev:
                    rec.flex_upgraded_to_standard = bool(ev["flex_upgraded_to_standard"])
                if "tool_calls_so_far" in ev:
                    rec.tool_calls_so_far = int(ev["tool_calls_so_far"])
                if ev.get("tool_name"):
                    rec.last_tool = str(ev["tool_name"])
                if "attempt" in ev:
                    rec.attempt = int(ev["attempt"])
                if "chunks_received" in ev:
                    rec.chunks_received = int(ev["chunks_received"])
                if "thought_chars" in ev:
                    rec.thought_chars = int(ev["thought_chars"])
                if "output_chars" in ev:
                    rec.output_chars = int(ev["output_chars"])
                if ev.get("last_chunk_at_utc"):
                    rec.last_chunk_at_utc = str(ev["last_chunk_at_utc"])
                if "cost_so_far_usd" in ev:
                    rec.cost_so_far_usd = float(ev["cost_so_far_usd"])
                if isinstance(ev.get("tokens_so_far"), dict):
                    rec.tokens_so_far = dict(ev["tokens_so_far"])
                ev_error = str(ev.get("error") or "").strip()[:240]
                ev_reason = str(ev.get("reason") or "").strip()[:240]
                if ev_error:
                    rec.last_error = ev_error
                elif ev_reason and rec.phase in ("upgrading_flex_to_standard", "retrying_api", "resume_replay_fallback"):
                    rec.last_error = ev_reason
                elif rec.phase == "api_responded":
                    rec.last_error = ""
                elif rec.phase == "tool_done" and not ev.get("is_error"):
                    rec.last_error = ""
                elif rec.phase == "finished" and not ev_error and str(ev.get("stop_reason") or "completed") == "completed":
                    rec.last_error = ""
                rec.updated_at_utc = str(ev.get("updated_at_utc") or datetime.now(timezone.utc).isoformat())
                ev_entry: dict[str, Any] = {
                    "phase": rec.phase,
                    "turn": rec.current_turn,
                    "tool": str(ev.get("tool_name") or ""),
                    "tier": rec.active_service_tier,
                    "cost_usd": rec.cost_so_far_usd,
                    "at": rec.updated_at_utc,
                }
                if ev_error:
                    ev_entry["error"] = ev_error
                if ev_reason:
                    ev_entry["reason"] = ev_reason
                rec.recent_events.append(ev_entry)
                snap = rec.progress_snapshot()
                if not rec.done_event.is_set() and self._jobs.get(job_id) is rec:
                    self._persist_job(job_id, snap)

        def _worker() -> None:
            try:
                res = run_fn(
                    task=task,
                    model_alias=model,
                    workspace=workspace,
                    attachment_paths=attachment_paths,
                    mode=norm_mode,
                    service_tier=norm_tier,
                    task_budget_usd=budget_val,
                    max_wall_sec=max_wall_sec,
                    max_turns=max_turns,
                    max_output_tokens=validated_max_out,
                    disable_tools=bool(disable_tools),
                    concise=bool(concise),
                    resume_task_id=resumed_tid,
                    conversation_id=conversation_id,
                    cancel_event=rec.cancel_event,
                    progress_callback=_on_progress,
                    task_id_override=job_id,
                )
                if not isinstance(res, dict):
                    res = {"status": "api_error", "stop_reason": "api_error", "error": "Unexpected non-dict result"}
                res_with_id = dict(res)
                res_with_id["job_id"] = job_id
                with self._lock:
                    rec.status = str(res_with_id.get("status") or "ok")
                    rec.phase = "finished"
                    rec.updated_at_utc = datetime.now(timezone.utc).isoformat()
                    rec.result = res_with_id
                    if self._jobs.get(job_id) is rec:
                        self._persist_job(job_id, res_with_id)
                    rec.done_event.set()
            except Exception as exc:
                err_payload = {
                    "status": "api_error",
                    "stop_reason": "api_error",
                    "job_id": job_id,
                    "task_id": job_id,
                    "error": str(exc),
                }
                with self._lock:
                    rec.status = "api_error"
                    rec.phase = "finished"
                    rec.updated_at_utc = datetime.now(timezone.utc).isoformat()
                    rec.result = err_payload
                    if self._jobs.get(job_id) is rec:
                        self._persist_job(job_id, err_payload)
                    rec.done_event.set()

        th = threading.Thread(target=_worker, name=f"api-brain-job-{job_id}", daemon=True)
        rec.thread = th
        th.start()

        return {
            "status": "running",
            "job_id": job_id,
            "task_id": job_id,
            "mode": norm_mode,
            "model": profile["label"],
            "requested_service_tier": norm_tier,
            "poll_hint": f"Call api_brain_poll(job_id='{job_id}', wait_sec=25) to stream progress or await completion.",
        }

    def poll_job(self, job_id: str, wait_sec: int = 25) -> dict[str, Any]:
        jid = (job_id or "").strip()
        if not jid:
            return {"status": "job_not_found", "job_id": jid, "error": "job_id is required."}
        try:
            jid = _validate_task_id(jid)
        except ValueError as exc:
            return {"status": "job_not_found", "job_id": jid, "error": str(exc)}

        clamped_wait = max(0.0, min(60.0, float(wait_sec or 0)))
        with self._lock:
            rec = self._jobs.get(jid)

        if rec is not None:
            if not rec.done_event.is_set() and clamped_wait > 0:
                rec.done_event.wait(timeout=clamped_wait)
            with self._lock:
                if rec.done_event.is_set() and rec.result is not None:
                    return dict(rec.result)
                return rec.progress_snapshot()

        # Disk fallback (survives MCP server restart)
        disk_path = self._resolve_jobs_dir() / f"{jid}.json"
        if disk_path.exists():
            try:
                data = json.loads(disk_path.read_text(encoding="utf-8"))
                if data.get("status") == "running":
                    rec_pid = int(data.get("pid") or 0)
                    if not _pid_is_alive(rec_pid):
                        data["status"] = "interrupted"
                        data["stop_reason"] = "interrupted"
                        ckpt_path = self._resolve_checkpoints_dir() / f"{jid}.json"
                        if ckpt_path.exists():
                            data["resume_task_id"] = jid
                            data["checkpoint_path"] = str(ckpt_path)
                        self._persist_job(jid, data)
                return data
            except Exception as exc:
                return {"status": "job_read_error", "job_id": jid, "error": str(exc)}

        return {"status": "job_not_found", "job_id": jid}

    def cancel_job(self, job_id: str = "", cancel_all: bool = False, wait_sec: float = 3.0) -> dict[str, Any]:
        targets: list[JobRecord] = []
        with self._lock:
            if cancel_all:
                targets = [rec for rec in self._jobs.values() if not rec.done_event.is_set()]
            else:
                jid = (job_id or "").strip()
                if not jid:
                    return {"status": "error", "error": "Provide job_id or set cancel_all=True."}
                rec = self._jobs.get(jid)
                if rec is not None:
                    targets = [rec]

        if not targets and not cancel_all:
            return {"status": "job_not_found", "job_id": (job_id or "").strip()}

        for rec in targets:
            rec.cancel_event.set()

        deadline = time.monotonic() + max(0.2, float(wait_sec))
        for rec in targets:
            rem = max(0.05, deadline - time.monotonic())
            rec.done_event.wait(timeout=rem)

        summaries: list[dict[str, Any]] = []
        cancelled_ids: list[str] = []
        with self._lock:
            for rec in targets:
                cancelled_ids.append(rec.job_id)
                if rec.done_event.is_set() and rec.result is not None:
                    summaries.append(dict(rec.result))
                else:
                    rec.status = "cancelling"
                    summaries.append(rec.progress_snapshot())
        return {
            "status": "cancelled",
            "cancelled_job_ids": cancelled_ids,
            "jobs": summaries,
        }

    def cancel_all(self, reason: str = "server_shutdown") -> None:
        self.cancel_job(cancel_all=True, wait_sec=2.0)


JOB_MANAGER = JobManager()

mcp = _MCPServerClass("api-brain")


@mcp.tool()
def api_brain_run(
    task: str = "",
    model: str = "neon_xhigh",
    workspace: str = "",
    attachment_paths: list[str] | None = None,
    mode: str = "full",
    service_tier: str = "auto",
    task_budget_usd: float = 10.00,
    max_wall_sec: int | None = None,
    max_turns: int = 450,
    max_output_tokens: int | None = None,
    disable_tools: bool = False,
    concise: bool = False,
    resume_task_id: str = "",
    conversation_id: str = "",
) -> str:
    """Synchronous Paid Gemini API call (`neon_xhigh` or `carbon_high`).

    - STRICT DEFAULT: For ALL flagged multi-turn, plan, verify, or resume tasks, use `api_brain_start` +
      `api_brain_poll` + `api_brain_cancel` instead so progress heartbeats stream live and cancellation works.
      Reserve `api_brain_run` strictly for trivial 1-turn non-tool queries or automated scripts.
    - Default Antigravity workflow stays Ultra end-to-end ($0); call Paid API ONLY when explicitly flagged.
    - `mode`: `"full"` (end-to-end execution including native Google Workspace CLIs `gslides`/`gdrive`/`gdocs`/`gsheets`/`gmail`/`gcalendar`, local MCP servers via `mcp_server_call`, Paid Gemini API `generate_image`, and pure-CUA delegation via `delegate_cua_to_ultra`), `"plan"` (explicit read-only Chief Architect), or `"verify"` (read-only audit).
    - `service_tier`: `"auto"`, `"flex"` (-50%), or `"standard"`. Blocking runs clamp `max_wall_sec` to 1800s.
    - `max_output_tokens`: Optional per-turn output cap (`1..65536`; leave unset for full `65536` max-intelligence headroom since thinking + visible output share this ceiling; auto-recovers once to `65536` if a lower cap starves thinking into `MAX_TOKENS`).
    - `disable_tools`: If `True`, omits all tool declarations so the model answers directly from the prompt and attachments in 1 turn.
    - `concise`: If `True`, activates the Concise Output Contract (short declarative sentences, zero run-on padding, strict length adherence).
    - Always echo the returned `footer` line verbatim at the end of your reply to the user.
    """
    maint = _maintenance_block_response()
    if maint is not None:
        return json.dumps(maint, indent=2)
    eff_wall = min(int(max_wall_sec), MAX_SYNC_RUN_WALL_SEC) if max_wall_sec is not None else None
    res = run_api_brain_task(
        task=task,
        model_alias=model,
        workspace=workspace,
        attachment_paths=attachment_paths,
        mode=mode,
        service_tier=service_tier,
        task_budget_usd=task_budget_usd,
        max_wall_sec=eff_wall,
        max_turns=max_turns,
        max_output_tokens=max_output_tokens,
        disable_tools=disable_tools,
        concise=concise,
        resume_task_id=resume_task_id,
        conversation_id=conversation_id,
    )
    return json.dumps(res, indent=2)


@mcp.tool()
def api_brain_start(
    task: str = "",
    model: str = "neon_xhigh",
    workspace: str = "",
    attachment_paths: list[str] | None = None,
    mode: str = "full",
    service_tier: str = "auto",
    task_budget_usd: float = 10.00,
    max_wall_sec: int | None = None,
    max_turns: int = 450,
    max_output_tokens: int | None = None,
    disable_tools: bool = False,
    concise: bool = False,
    resume_task_id: str = "",
    conversation_id: str = "",
) -> str:
    """Start a non-blocking Raw Paid Gemini API task in the background and immediately return its `job_id` (DEFAULT for all flagged tasks).

    Supports `max_output_tokens` (`1..65536`; leave unset for full `65536` headroom), `disable_tools=True` (direct single-turn no-tool reasoning), and
    `concise=True` (Concise Output Contract). Follow up with `api_brain_poll(job_id=..., wait_sec=25)` to stream
    live chunk/turn/tool/cost heartbeats and retrieve the final payload, or call `api_brain_cancel(job_id=...)`
    to stop cleanly and save a resumable checkpoint at $0 extra API cost.
    """
    maint = _maintenance_block_response()
    if maint is not None:
        return json.dumps(maint, indent=2)
    res = JOB_MANAGER.start_job(
        task=task,
        model=model,
        workspace=workspace,
        attachment_paths=attachment_paths,
        mode=mode,
        service_tier=service_tier,
        task_budget_usd=task_budget_usd,
        max_wall_sec=max_wall_sec,
        max_turns=max_turns,
        max_output_tokens=max_output_tokens,
        disable_tools=disable_tools,
        concise=concise,
        resume_task_id=resume_task_id,
        conversation_id=conversation_id,
    )
    return json.dumps(res, indent=2)


@mcp.tool()
def api_brain_poll(job_id: str, wait_sec: int = 25) -> str:
    """Long-poll an async `api_brain_start` job for live turn/tool/cost progress or the completed result payload."""
    res = JOB_MANAGER.poll_job(job_id=job_id, wait_sec=wait_sec)
    return json.dumps(res, indent=2)


@mcp.tool()
def api_brain_cancel(job_id: str = "", cancel_all: bool = False) -> str:
    """Cooperatively cancel an active `api_brain_start` job (terminates child process groups and saves a resumable checkpoint at $0)."""
    res = JOB_MANAGER.cancel_job(job_id=job_id, cancel_all=cancel_all)
    return json.dumps(res, indent=2)


@mcp.tool()
def api_brain_session_pin(
    conversation_id: str,
    model: str = "neon_xhigh",
    mode: str = "full",
    service_tier: str = "auto",
    clear: bool = False,
) -> str:
    """Pin or clear session-sticky API Brain routing (`model`, `mode`, `service_tier`) for a specific `conversation_id`."""
    maint = _maintenance_block_response()
    if maint is not None:
        return json.dumps(maint, indent=2)
    led = SpendLedger()
    if clear:
        existed = led.clear_session_pin(conversation_id)
        return json.dumps(
            {
                "status": "cleared",
                "conversation_id": (conversation_id or "").strip(),
                "existed": existed,
                "session_pin": None,
                "summary": led.recent_summary(conversation_id=conversation_id),
            },
            indent=2,
        )
    pin = led.set_session_pin(
        conversation_id=conversation_id,
        model_alias=model,
        mode=mode,
        service_tier=service_tier,
    )
    return json.dumps(
        {
            "status": "pinned",
            "session_pin": pin,
            "summary": led.recent_summary(conversation_id=conversation_id),
        },
        indent=2,
    )


@mcp.tool()
def api_brain_turn_stats(conversation_id: str = "", api_task_id: str = "") -> str:
    """Return exact end-of-turn usage footer showing API spend + API tokens + Ultra tokens (turn & session)."""
    stats = compute_turn_stats(conversation_id=conversation_id, api_task_id=api_task_id)
    return json.dumps(stats, indent=2)


@mcp.tool()
def api_brain_status(conversation_id: str = "") -> str:
    """Return today's spend vs. global daily limit, active throttle tier, active async jobs, version, staleness, and session pin."""
    led = SpendLedger()
    summary = led.recent_summary(conversation_id=conversation_id)
    code_stale, stale_files = _check_code_staleness()
    summary["server_version"] = SERVER_VERSION
    summary["server_pid"] = os.getpid()
    summary["server_started_at_utc"] = _SERVER_STARTED_AT_UTC
    summary["google_genai_version"] = _GOOGLE_GENAI_VERSION
    summary["code_stale"] = code_stale
    summary["stale_files"] = stale_files
    summary["maintenance_in_progress"] = _is_maintenance_active()[0]
    summary["active_jobs"] = JOB_MANAGER.list_active_summaries()
    summary["loaded_tools"] = list(LOADED_TOOLS)
    return json.dumps(summary, indent=2)


@mcp.tool()
def api_brain_set_budget(
    daily_limit_usd: float | None = None,
    bump_today_usd: float | None = None,
    flex_threshold_pct: float | None = None,
) -> str:
    """Update the global daily spend limit, add a today-only bump (e.g. `bump +$5`), or tune the Flex throttle %."""
    maint = _maintenance_block_response()
    if maint is not None:
        return json.dumps(maint, indent=2)
    led = SpendLedger()
    changes: list[str] = []
    if daily_limit_usd is not None:
        led.set_global_daily_limit(float(daily_limit_usd))
        changes.append(f"global_daily_limit_usd=${float(daily_limit_usd):.2f}")
    if bump_today_usd is not None:
        new_bump = led.bump_today(float(bump_today_usd))
        changes.append(f"today_bump_usd=${new_bump:.2f}")
    if flex_threshold_pct is not None:
        # Accept either 0.80 or 80
        pct = float(flex_threshold_pct)
        if pct > 1.0:
            pct = pct / 100.0
        led.set_flex_threshold(pct)
        changes.append(f"flex_threshold_pct={pct * 100:.0f}%")
    summary = led.recent_summary()
    summary["changes_applied"] = changes
    return json.dumps(summary, indent=2)


@mcp.tool()
def api_brain_ping(model: str = "neon_xhigh", service_tier: str = "auto", conversation_id: str = "") -> str:
    """Run a tiny live verification call against the Raw Paid Gemini API to confirm Keychain auth and thinking tokens."""
    maint = _maintenance_block_response()
    if maint is not None:
        return json.dumps(maint, indent=2)
    led = SpendLedger()
    profile = resolve_model_profile(model)
    dec = led.decide_tier(service_tier=service_tier)
    if not dec.allowed:
        return json.dumps({"status": "daily_limit_reached", "summary": led.recent_summary(conversation_id=conversation_id)}, indent=2)

    api_key = get_api_key()
    if not api_key:
        return json.dumps(
            {
                "status": "missing_api_key",
                "error": "No Gemini API key configured. Set GEMINI_API_KEY (or store in macOS Keychain service 'antigravity-api-brain-gemini').",
            },
            indent=2,
        )

    client = genai.Client(api_key=api_key)
    tier = dec.tier
    upgraded_from_flex = False

    def _call_ping(use_tier: str) -> Any:
        return client.models.generate_content(
            model=profile["model_id"],
            contents="Reply with exactly one line: API_BRAIN_LIVE_OK followed by the product of 17 and 23.",
            config=types.GenerateContentConfig(
                http_options=types.HttpOptions(timeout=PING_HTTP_TIMEOUT_MS),
                service_tier=types.ServiceTier.FLEX if use_tier == "flex" else types.ServiceTier.STANDARD,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.HIGH if profile["thinking_level"] == "high" else types.ThinkingLevel.XHIGH,
                ),
                max_output_tokens=4096,
            ),
        )

    try:
        resp = _call_ping(tier)
    except Exception as exc:
        if tier == "flex" and _is_transient_api_error(exc) and led.decide_tier(service_tier="standard").allowed:
            try:
                tier = "standard"
                upgraded_from_flex = True
                resp = _call_ping(tier)
            except Exception as exc2:
                return json.dumps(
                    {
                        "status": "api_error",
                        "model_id": profile["model_id"],
                        "service_tier": tier,
                        "error": str(exc2),
                    },
                    indent=2,
                )
        else:
            return json.dumps(
                {
                    "status": "api_error",
                    "model_id": profile["model_id"],
                    "service_tier": tier,
                    "error": str(exc),
                },
                indent=2,
            )

    um = getattr(resp, "usage_metadata", None)
    p_tok = int(getattr(um, "prompt_token_count", 0) or 0) if um else 0
    c_tok = int(getattr(um, "cached_content_token_count", 0) or 0) if um else 0
    cand_tok = int(getattr(um, "candidates_token_count", 0) or 0) if um else 0
    th_tok = int(getattr(um, "thoughts_token_count", 0) or 0) if um else 0
    t_tok = int(getattr(um, "total_token_count", 0) or 0) if um else 0

    cost, unc_in, cac_in, billed_out = compute_turn_cost_usd(
        model_id=profile["model_id"],
        tier=tier,
        prompt_tokens=p_tok,
        cached_tokens=c_tok,
        candidates_tokens=cand_tok,
        thoughts_tokens=th_tok,
        total_tokens=t_tok,
    )
    vis_out = max(0, billed_out - th_tok)
    ping_task_id = f"ping_{uuid.uuid4().hex[:8]}"
    led.record_call(
        task_id=ping_task_id,
        turn_idx=1,
        model_id=profile["model_id"],
        thinking_level=profile["thinking_level"],
        service_tier=tier,
        uncached_in_tokens=unc_in,
        cached_in_tokens=cac_in,
        output_tokens=vis_out,
        thoughts_tokens=th_tok,
        cost_usd=cost,
        task_preview="api_brain_ping",
        conversation_id=conversation_id,
    )
    post_dec = led.decide_tier()
    footer = format_telemetry_footer(
        profile_label=profile["label"],
        tier_used="flex_to_standard" if upgraded_from_flex else tier,
        turns=1,
        think_tok=th_tok,
        out_tok=vis_out,
        uncached_in=unc_in,
        cached_in=cac_in,
        task_cost_usd=cost,
        post_decision=post_dec,
        conversation_id=conversation_id,
    )
    return json.dumps(
        {
            "status": "ok",
            "task_id": ping_task_id,
            "reply": extract_visible_text(resp),
            "model_id": profile["model_id"],
            "thinking_level": profile["thinking_level"],
            "service_tier": tier,
            "flex_upgraded_to_standard": upgraded_from_flex,
            "thoughts_tokens": th_tok,
            "visible_output_tokens": vis_out,
            "cost_usd": round(cost, 6),
            "footer": footer,
        },
        indent=2,
    )


def _install_shutdown_handlers() -> None:
    atexit.register(JOB_MANAGER.cancel_all, "atexit")

    def _handle_signal(signum: int, _frame: Any) -> None:
        JOB_MANAGER.cancel_all(f"signal_{signum}")
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handle_signal)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for stdio MCP transport (plus --version / --status / --help)."""
    args = sys.argv[1:] if argv is None else list(argv)
    if "--help" in args or "-h" in args:
        print(
            f"autobot-api-brain-mcp {SERVER_VERSION}\n\n"
            "Budget-capped Gemini 4 stdio MCP router (SQLite WAL daily cap, 80% Flex -50% throttle,\n"
            "async start/poll/cancel jobs, Full-Stays-Full Workspace/MCP/Image tools, and resumable checkpoints).\n\n"
            "Usage:\n"
            "  autobot-api-brain-mcp            Run MCP server over stdio\n"
            "  autobot-api-brain-mcp --status   Print local ledger & config status JSON ($0, offline)\n"
            "  autobot-api-brain-mcp --version  Print server version\n\n"
            "Environment:\n"
            "  GEMINI_API_KEY / API_BRAIN_GEMINI_API_KEY  API key (macOS Keychain used if unset)\n"
            "  API_BRAIN_DB_PATH                          Override spend_ledger.db path\n"
            "  API_BRAIN_TZ                               IANA timezone for daily cap reset\n"
        )
        return 0
    if "--version" in args or "-V" in args:
        print(SERVER_VERSION)
        return 0
    if "--status" in args:
        print(api_brain_status())
        return 0

    try:
        SpendLedger().checkpoint_wal("TRUNCATE")
    except Exception:
        pass
    try:
        JOB_MANAGER.prune_old_jobs()
    except Exception:
        pass
    _install_shutdown_handlers()
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
