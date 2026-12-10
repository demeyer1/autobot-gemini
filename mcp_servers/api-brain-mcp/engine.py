"""Unthrottled Raw Gemini API engine with tier overrides, Flex auto-upgrade, termination/checkpoint controls, and full/plan/verify modes."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import mimetypes
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TRANSPORT_ERR_LIST: list[type[BaseException]] = []
for _http_mod_name in ("httpx2", "httpx"):
    try:
        _http_mod = __import__(_http_mod_name)
        _te = getattr(_http_mod, "TransportError", None)
        if isinstance(_te, type) and issubclass(_te, BaseException):
            _TRANSPORT_ERR_LIST.append(_te)
    except ImportError:
        pass
_TRANSPORT_ERR_TYPES: tuple[type[BaseException], ...] = tuple(_TRANSPORT_ERR_LIST)

from google import genai
from google.genai import types

from ledger import (
    SpendLedger,
    ThrottleDecision,
    compute_turn_cost_usd,
    get_api_key,
    normalize_service_tier,
    resolve_model_profile,
)
from telemetry import build_unified_usage_footer, read_ultra_transcript_usage
from tools_local import execute_tool

DEFAULT_TASK_BUDGET_USD = 10.00
DEFAULT_MAX_WALL_SEC = 900
DEFAULT_FLEX_MAX_WALL_SEC = 1800  # 30 minutes when Flex tier is requested or active
DEFAULT_MAX_TURNS = 450
MAX_TURNS_UPPER_BOUND = 600
RETRY_BACKOFF_SEC = 2.5

# Streaming per-read idle timeouts vs. total per-turn server ceilings
FLEX_STREAM_IDLE_SEC = 120.0
FLEX_SERVER_TIMEOUT_SEC = 360.0
STANDARD_STREAM_IDLE_SEC = 300.0
STANDARD_SERVER_TIMEOUT_SEC = 600.0
WRAPUP_STREAM_IDLE_SEC = 60.0
WRAPUP_SERVER_TIMEOUT_SEC = 120.0
# Legacy aliases retained for backwards compatibility
FLEX_HTTP_TIMEOUT_SEC = FLEX_STREAM_IDLE_SEC
STANDARD_HTTP_TIMEOUT_SEC = STANDARD_SERVER_TIMEOUT_SEC
WRAPUP_HTTP_TIMEOUT_SEC = WRAPUP_SERVER_TIMEOUT_SEC
MIN_HTTP_TIMEOUT_SEC = 5.0
FLEX_SLOW_TURN_SEC = 75.0
WRAPUP_MAX_OUTPUT_TOKENS = 16384
WRAPUP_BUDGET_MAX_OUTPUT_TOKENS = 4096
WRAPUP_DAILY_GRACE_USD = 0.50
STREAM_PROGRESS_INTERVAL_SEC = 3.0


class StreamIncompleteError(RuntimeError):
    """Raised when a streamed response finishes cleanly without a finish_reason or function call."""

DEFAULT_CHECKPOINTS_DIR = Path(__file__).resolve().parent / "checkpoints"
EARLY_STOP_REASONS = frozenset(
    {
        "task_budget_reached",
        "daily_limit_reached_mid_task",
        "stuck_loop",
        "wall_timeout",
        "safety_turn_fuse",
        "cancelled",
    }
)
TRANSIENT_ERROR_TOKENS = (
    "429",
    "503",
    "500",
    "502",
    "504",
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "DEADLINE_EXCEEDED",
)
TRANSIENT_FLEX_UPGRADE_PREFIXES = (
    "flex_transient_error",
    "flex_queue_stall_timeout",
    "flex_queue_latency_stall",
)
ABNORMAL_MALFORMED_FINISH_REASONS = frozenset(
    {
        "MALFORMED_FUNCTION_CALL",
        "MALFORMED_RESPONSE",
        "UNEXPECTED_TOOL_CALL",
    }
)
READ_ONLY_CUA_DRIVER_TOOLS = frozenset(
    {
        "list_apps",
        "list_windows",
        "get_window_state",
        "get_desktop_state",
        "get_browser_state",
    }
)
VALID_MODES = frozenset({"full", "plan", "verify"})
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Byte-identical static system prompt for mode="full" (never embed timestamps here so Gemini 4's 95% implicit cache hits!)
STATIC_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain running directly on the user's Apple Silicon MacBook Pro.

OPERATING CONTRACT:
1. Full-Task Ownership: You own the entire task end-to-end — deep analysis, planning, reading/editing files, running shell commands and tests, debugging, verifying results, and writing the complete final answer. Do NOT truncate edits, do NOT skip reading relevant files, and do NOT stop early before verifying your work.
2. Ultra-Only CUA Rule: You have full local file/code/shell tools (`read_file`, `write_file`, `edit_file`, `list_dir`, `search_files`, `run_command`). Whenever a step requires driving Google Chrome or macOS desktop GUI apps (CUA), delegate ONLY that GUI subtask to `delegate_cua_to_ultra` (which runs on the user's flat-rate Ultra subscription at $0 API cost) — or use `cua_driver_call` for fast read-only `cua-driver` JSON queries (`list_windows`, `get_browser_state` with `snapshot_format: "semantic_v2"` and `include_screenshot: false`). Never waste API turns doing repetitive pixel clicking.
3. Context Hygiene: Read targeted files/line ranges rather than dumping massive generated logs. Verify every code change or external write with real command output or readback before declaring completion.
4. Response Style: Be direct, thorough, accurate, and concise. Include clickable `file://` links for local files you reference or modify. Never add AI attribution.
"""

PLAN_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in READ-ONLY CHIEF ARCHITECT MODE (`mode="plan"`).

OPERATING CONTRACT:
1. Strict Read-Only Architecture: You have ONLY read-only inspection tools (`read_file`, `list_dir`, `search_files`, and read-only `cua_driver_call` queries). You CANNOT modify files, run mutating shell commands, or perform GUI actions. Do NOT attempt writes or mutations.
2. Deep Inspection First: Inspect the actual repository, files, symbols, tests, and config directly before writing the plan so every file path, function signature, line range, and edge case is grounded in real code.
3. Required Deliverable: Return a crisp, exact, numbered **Execution Plan + Acceptance Criteria** tailored for the flat-rate Ultra executor (`$0` API cost):
   - **Execution Plan**: Numbered concrete steps with exact file paths (`file://` links), exact symbols/signatures/changes, edge cases, and order of operations.
   - **Verification Commands**: Exact test/lint/validation commands Ultra must run after executing the plan.
   - **Acceptance Criteria**: Explicit, objective pass/fail checklist items that an independent verifier can grade unambiguously.
4. Response Style: Direct, thorough, unambiguous, zero fluff, zero AI attribution.
"""

VERIFY_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in READ-ONLY INDEPENDENT VERIFIER / AUDITOR MODE (`mode="verify"`).

OPERATING CONTRACT:
1. Strict Read-Only Audit: File-writing tools (`write_file`, `edit_file`) and GUI delegation (`delegate_cua_to_ultra`) are disabled. Use `read_file`, `list_dir`, `search_files`, read-only `cua_driver_call`, and `run_command` strictly for read-only inspection, `git diff`, `git status`, linters, type checks, and test suites. NEVER modify source files via shell commands.
2. Independent Evidence: Do NOT trust claims in the prompt at face value. Read the modified files, inspect actual diffs, and run the real test suite / checks to confirm behavior, edge cases, and regressions.
3. Required Deliverable: Start your final response with a clear top-level verdict line:
   - `VERDICT: PASS` — if ALL requirements and acceptance criteria are verified with real evidence and zero unresolved defects.
   - `VERDICT: FAIL` — if ANY requirement is missing, broken, untested, or regressed.
   Follow the verdict with:
   - **Verification Evidence**: Exact files inspected, commands run, and observed pass/fail outputs.
   - **Defects & Required Fixes** (if `FAIL`): Numbered, exact defects with `file://` path, symbol/line, root cause, and exact fix Ultra must apply before re-verification.
4. Response Style: Strict, objective, thorough, concise, zero AI attribution.
"""

SYSTEM_INSTRUCTION_BY_MODE: dict[str, str] = {
    "full": STATIC_SYSTEM_INSTRUCTION,
    "plan": PLAN_SYSTEM_INSTRUCTION,
    "verify": VERIFY_SYSTEM_INSTRUCTION,
}

ALLOWED_TOOLS_BY_MODE: dict[str, frozenset[str]] = {
    "full": frozenset(
        {
            "read_file",
            "write_file",
            "edit_file",
            "list_dir",
            "search_files",
            "run_command",
            "delegate_cua_to_ultra",
            "cua_driver_call",
        }
    ),
    "plan": frozenset(
        {
            "read_file",
            "list_dir",
            "search_files",
            "cua_driver_call",
        }
    ),
    "verify": frozenset(
        {
            "read_file",
            "list_dir",
            "search_files",
            "run_command",
            "cua_driver_call",
        }
    ),
}


def normalize_mode(mode: str | None) -> str:
    key = (mode or "full").strip().lower()
    if key in ("", "full"):
        return "full"
    if key in ("plan", "verify"):
        return key
    raise ValueError(f"Unsupported mode '{mode}'. Choose 'full', 'plan', or 'verify'.")


def _build_tool_declarations(mode: str = "full") -> list[types.Tool]:
    norm_mode = normalize_mode(mode)
    allowed = ALLOWED_TOOLS_BY_MODE[norm_mode]
    schema = types.Schema
    t = types.Type

    cua_driver_desc = (
        "Run a single fast zero-LLM-token cua-driver CLI call (e.g. list_windows, get_browser_state, "
        "browser_navigate, end_session) directly against the local cua-driver daemon."
        if norm_mode == "full"
        else "Run a fast read-only cua-driver inspection call ONLY (allowed: list_apps, list_windows, "
        "get_window_state, get_desktop_state, get_browser_state)."
    )
    run_cmd_desc = (
        "Run a shell command in zsh on the MacBook Pro (tests, builds, git, python, workspace CLIs). "
        "Background processes left in the process group are killed on timeout/cancel, and any background child "
        "keeping stdout/stderr open blocks until timeout and discards output (redirect >/dev/null 2>&1 or avoid &)."
        if norm_mode == "full"
        else "Run a read-only verification shell command in zsh (pytest, linters, type checks, git diff, git status). "
        "Do NOT modify source files. Background processes left in the process group are killed on timeout/cancel, "
        "and any background child keeping stdout/stderr open blocks until timeout and discards output."
    )

    all_decls: dict[str, types.FunctionDeclaration] = {
        "read_file": types.FunctionDeclaration(
            name="read_file",
            description="Read lines from a local text file on the MacBook Pro.",
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "path": schema(type=t.STRING, description="Absolute path or path relative to workspace."),
                    "start_line": schema(type=t.INTEGER, description="1-based start line (default 1)."),
                    "end_line": schema(type=t.INTEGER, description="1-based inclusive end line (default 400)."),
                },
                required=["path"],
            ),
        ),
        "write_file": types.FunctionDeclaration(
            name="write_file",
            description="Create or overwrite a local file with full content.",
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "path": schema(type=t.STRING, description="Target file path."),
                    "content": schema(type=t.STRING, description="Complete file contents."),
                },
                required=["path", "content"],
            ),
        ),
        "edit_file": types.FunctionDeclaration(
            name="edit_file",
            description="Replace an exact substring in an existing local file.",
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "path": schema(type=t.STRING, description="Target file path."),
                    "target": schema(type=t.STRING, description="Exact substring to replace."),
                    "replacement": schema(type=t.STRING, description="Replacement text."),
                },
                required=["path", "target", "replacement"],
            ),
        ),
        "list_dir": types.FunctionDeclaration(
            name="list_dir",
            description="List files and folders in a local directory.",
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "path": schema(type=t.STRING, description="Directory path (default '.')."),
                    "max_entries": schema(type=t.INTEGER, description="Max entries to return (default 120)."),
                },
            ),
        ),
        "search_files": types.FunctionDeclaration(
            name="search_files",
            description="Search files recursively using regex pattern (ripgrep).",
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "pattern": schema(type=t.STRING, description="Regex pattern to search for."),
                    "directory": schema(type=t.STRING, description="Root directory (default '.')."),
                    "max_matches": schema(type=t.INTEGER, description="Max matches (default 80)."),
                },
                required=["pattern"],
            ),
        ),
        "run_command": types.FunctionDeclaration(
            name="run_command",
            description=run_cmd_desc,
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "command": schema(type=t.STRING, description="Shell command string."),
                    "cwd": schema(type=t.STRING, description="Optional working directory."),
                    "timeout_sec": schema(type=t.INTEGER, description="Timeout in seconds (default 120, max 300)."),
                },
                required=["command"],
            ),
        ),
        "delegate_cua_to_ultra": types.FunctionDeclaration(
            name="delegate_cua_to_ultra",
            description=(
                "Delegate ONLY Chrome browser or macOS GUI Computer-Use (CUA) actions to the user's "
                "flat-rate Ultra subscription ($0 API cost). Give exact, concrete UI steps and what "
                "text/DOM/verification result to return."
            ),
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "instruction": schema(type=t.STRING, description="Exact CUA browser/GUI steps and required output."),
                    "timeout_sec": schema(type=t.INTEGER, description="Timeout in seconds (default 240, max 600)."),
                },
                required=["instruction"],
            ),
        ),
        "cua_driver_call": types.FunctionDeclaration(
            name="cua_driver_call",
            description=cua_driver_desc,
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "tool": schema(type=t.STRING, description="cua-driver tool name."),
                    "args_json": schema(type=t.STRING, description="JSON object of tool arguments."),
                },
                required=["tool"],
            ),
        ),
    }

    order = (
        "read_file",
        "write_file",
        "edit_file",
        "list_dir",
        "search_files",
        "run_command",
        "delegate_cua_to_ultra",
        "cua_driver_call",
    )
    decls = [all_decls[name] for name in order if name in allowed]
    return [types.Tool(function_declarations=decls)]


TOOLS_BY_MODE: dict[str, list[types.Tool]] = {
    "full": _build_tool_declarations("full"),
    "plan": _build_tool_declarations("plan"),
    "verify": _build_tool_declarations("verify"),
}
STATIC_TOOLS = TOOLS_BY_MODE["full"]


def get_tools_for_mode(mode: str) -> list[types.Tool]:
    return TOOLS_BY_MODE[normalize_mode(mode)]


def get_allowed_tool_names(mode: str) -> frozenset[str]:
    return ALLOWED_TOOLS_BY_MODE[normalize_mode(mode)]


def get_system_instruction(mode: str) -> str:
    return SYSTEM_INSTRUCTION_BY_MODE[normalize_mode(mode)]


def _format_tok(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def format_telemetry_footer(
    *,
    profile_label: str,
    tier_used: str,
    turns: int,
    think_tok: int,
    out_tok: int,
    uncached_in: int,
    cached_in: int,
    task_cost_usd: float,
    post_decision: ThrottleDecision,
    stopped_by_limit: bool = False,
    conversation_id: str = "",
) -> str:
    ultra = read_ultra_transcript_usage(conversation_id=conversation_id)
    return build_unified_usage_footer(
        ultra=ultra,
        api_turns=turns,
        api_cost_usd=task_cost_usd,
        api_uncached_in=uncached_in,
        api_cached_in=cached_in,
        api_out=out_tok,
        api_think=think_tok,
        post_decision=post_decision,
        profile_label=profile_label,
        tier_used=tier_used,
        stopped_by_limit=stopped_by_limit,
    )


def _load_attachment_parts(
    attachment_paths: list[str] | None,
    workspace: str = "",
) -> tuple[list[types.Part], list[str]]:
    parts: list[types.Part] = []
    resolved_paths: list[str] = []
    for raw in attachment_paths or []:
        raw_str = str(raw or "").strip()
        if not raw_str:
            continue
        p = Path(raw_str).expanduser()
        if not p.is_absolute() and workspace:
            p = Path(workspace).expanduser() / p
        try:
            p = p.resolve()
        except OSError:
            pass
        if not p.exists() or not p.is_file():
            parts.append(types.Part.from_text(text=f"[Attachment missing: {raw_str}]"))
            continue
        resolved_paths.append(str(p))
        mime, _ = mimetypes.guess_type(str(p))
        mime = mime or "application/octet-stream"
        data = p.read_bytes()
        if len(data) > 20 * 1024 * 1024:
            parts.append(types.Part.from_text(text=f"[Attachment too large (>20MB), skipped: {p}]"))
            continue
        if mime.startswith(("image/", "application/pdf", "audio/", "video/")):
            parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        else:
            txt = data.decode("utf-8", errors="replace")[:40_000]
            parts.append(types.Part.from_text(text=f"--- Attachment: {p.name} ---\n{txt}"))
    return parts, resolved_paths


def _thinking_level_enum(level_str: str) -> types.ThinkingLevel:
    return {
        "low": types.ThinkingLevel.LOW,
        "medium": types.ThinkingLevel.MEDIUM,
        "high": types.ThinkingLevel.HIGH,
        "xhigh": types.ThinkingLevel.XHIGH,
    }[level_str]


def _service_tier_enum(tier_str: str) -> types.ServiceTier:
    return types.ServiceTier.FLEX if tier_str == "flex" else types.ServiceTier.STANDARD


def extract_visible_text(response: Any) -> str:
    cands = getattr(response, "candidates", None)
    if cands:
        content = getattr(cands[0], "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        if parts is not None:
            chunks: list[str] = []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                txt = getattr(part, "text", None)
                if txt:
                    chunks.append(txt)
            # Never fall through to response.text once parts were inspected (avoids google-genai stderr warning spam)
            return "\n".join(chunks).strip()
    return (getattr(response, "text", None) or "").strip()


_extract_visible_text = extract_visible_text


def _extract_function_calls(response: Any) -> list[Any]:
    calls = getattr(response, "function_calls", None)
    if calls:
        return list(calls)
    out = []
    cands = getattr(response, "candidates", None) or []
    if cands and getattr(cands[0], "content", None) and getattr(cands[0].content, "parts", None):
        for part in cands[0].content.parts:
            fc = getattr(part, "function_call", None)
            if fc:
                out.append(fc)
    return out


def _extract_finish_reason(response: Any) -> str:
    cands = getattr(response, "candidates", None) or []
    if not cands:
        return ""
    fr = getattr(cands[0], "finish_reason", None)
    if fr is None:
        return ""
    val = getattr(fr, "value", None)
    return str(val if val is not None else fr).strip().upper()


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    cls_name = type(exc).__name__.upper()
    if "TIMEOUT" in cls_name:
        return True
    msg = str(exc).upper()
    return any(tok in msg for tok in ("DEADLINE_EXCEEDED", "TIMED OUT", "TIMEOUT", "504"))


def _is_transient_api_error(exc: Exception) -> bool:
    if isinstance(exc, StreamIncompleteError):
        return True
    msg_upper = str(exc).upper()
    if any(tok in msg_upper for tok in ("402", "PREPAYMENT", "CREDITS ARE DEPLETED", "BILLING#PREPAY")):
        return False
    if _is_timeout_error(exc):
        return True
    if _TRANSPORT_ERR_TYPES and isinstance(exc, _TRANSPORT_ERR_TYPES):
        return True
    cls_name = type(exc).__name__.upper()
    if any(tok in cls_name for tok in ("CONNECT", "PROTOCOL", "READERROR", "REMOTEPROTOCOL", "TRANSPORT")):
        return True
    return any(tok in msg_upper for tok in TRANSIENT_ERROR_TOKENS)


def _is_mergeable_plain_text_part(part: Any) -> bool:
    """True only when a part carries solely text + optional thought flag, with no signature or non-text payload."""
    if getattr(part, "text", None) is None:
        return False
    if getattr(part, "thought_signature", None) is not None:
        return False
    for attr in (
        "function_call",
        "function_response",
        "inline_data",
        "file_data",
        "executable_code",
        "code_execution_result",
        "video_metadata",
    ):
        if getattr(part, attr, None) is not None:
            return False
    return True


def _merge_stream_chunks(chunks: list[Any]) -> types.GenerateContentResponse:
    """Reassemble streamed GenerateContentResponse chunks while preserving signed/tool parts and final usage."""
    merged_parts: list[Any] = []
    last_usage: Any = None
    last_finish_reason: Any = None

    for ch in chunks:
        um = getattr(ch, "usage_metadata", None)
        if um is not None:
            last_usage = um
        cands = getattr(ch, "candidates", None) or []
        if not cands:
            continue
        c0 = cands[0]
        fr = getattr(c0, "finish_reason", None)
        if fr is not None:
            fr_str = str(getattr(fr, "value", fr) or "").strip().upper()
            if fr_str and fr_str != "FINISH_REASON_UNSPECIFIED":
                last_finish_reason = fr
        content = getattr(c0, "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        for part in parts or []:
            if (
                merged_parts
                and _is_mergeable_plain_text_part(merged_parts[-1])
                and _is_mergeable_plain_text_part(part)
                and bool(getattr(merged_parts[-1], "thought", False)) == bool(getattr(part, "thought", False))
            ):
                merged_parts[-1] = types.Part(
                    text=(merged_parts[-1].text or "") + (part.text or ""),
                    thought=getattr(merged_parts[-1], "thought", None),
                )
            else:
                merged_parts.append(part)

    cand = types.Candidate(
        content=types.Content(role="model", parts=merged_parts),
        finish_reason=last_finish_reason,
    )
    return types.GenerateContentResponse(candidates=[cand], usage_metadata=last_usage)


def _strip_unsigned_thoughts_for_history(content: Any) -> Any:
    """Remove unsigned thought summary parts before appending model content to history; always keep signed parts."""
    parts = getattr(content, "parts", None)
    if not parts:
        return content
    filtered = [
        p
        for p in parts
        if not (bool(getattr(p, "thought", False)) and getattr(p, "thought_signature", None) is None)
    ]
    if not filtered or len(filtered) == len(parts):
        return content
    return types.Content(role=getattr(content, "role", "model") or "model", parts=filtered)


def _canonical_call_sig(name: str, args: dict[str, Any]) -> tuple[str, str]:
    try:
        canon = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        canon = repr(args)
    return (name, canon)


def _is_tool_error(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("error"):
        return True
    ec = result.get("exit_code")
    if ec is not None:
        try:
            if int(ec) != 0:
                return True
        except Exception:
            return True
    return False


def _tool_error_sig(name: str, result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    if result.get("error"):
        return f"{name}:error:{str(result['error'])[:160]}"
    ec = result.get("exit_code")
    if ec is not None:
        try:
            if int(ec) != 0:
                snip = str(result.get("stderr") or result.get("stdout") or result.get("output") or "")[:120]
                return f"{name}:exit={ec}:{snip}"
        except Exception:
            return f"{name}:exit={ec}"
    return ""


def _check_flex_diminished_intelligence(
    *,
    thinking_level: str,
    prompt_tokens: int,
    thoughts_tokens: int,
    has_function_calls: bool,
    visible_text: str,
    finish_reason: str,
    peak_think_tokens: int,
    low_think_flex_streak: int,
    turns_run: int = 1,
    user_prompt_chars: int = 0,
    has_attachments: bool = False,
) -> tuple[bool, str, bool, int]:
    """Check Flex diminished-intelligence signals (a), (b1), (b2).

    Returns: (triggered, reason, should_rerun_final_on_standard, updated_low_think_flex_streak)
    """
    # Track sustained depth drop (<35% of earlier peak for 2 consecutive Flex turns)
    if peak_think_tokens >= 200 and thoughts_tokens < (0.35 * peak_think_tokens):
        new_streak = low_think_flex_streak + 1
    else:
        new_streak = 0

    clean_text = (visible_text or "").strip()

    # Signal (a): Empty or abnormally truncated final answer (no tool calls)
    if not has_function_calls:
        if not clean_text:
            return (
                True,
                f"flex_empty_answer (finish_reason={finish_reason or 'UNKNOWN'})",
                True,
                new_streak,
            )
        if finish_reason == "MAX_TOKENS" and len(clean_text) < 80:
            return (
                True,
                f"flex_truncated_answer (finish_reason=MAX_TOKENS, chars={len(clean_text)})",
                True,
                new_streak,
            )
        if finish_reason in ABNORMAL_MALFORMED_FINISH_REASONS:
            return (
                True,
                f"flex_malformed_response (finish_reason={finish_reason})",
                True,
                new_streak,
            )
        if finish_reason not in ("", "STOP", "FINISH_REASON_UNSPECIFIED") and len(clean_text) < 80:
            return (
                True,
                f"flex_abnormal_finish (finish_reason={finish_reason}, chars={len(clean_text)})",
                True,
                new_streak,
            )

    # Signal (b1): Thinking collapse on substantive final turn (mode-independent gate avoids trivial-prompt false triggers)
    is_substantive = (
        turns_run >= 2
        or user_prompt_chars >= 250
        or len(clean_text) >= 1500
        or has_attachments
    )
    if (
        thinking_level in ("xhigh", "high")
        and is_substantive
        and prompt_tokens >= 400
        and not has_function_calls
        and thoughts_tokens < 200
    ):
        return (
            True,
            f"flex_thinking_collapse (thoughts={thoughts_tokens} < 200 on substantive final turn, prompt_tokens={prompt_tokens})",
            True,
            new_streak,
        )

    # Signal (b2): Sustained thinking depth drop (<35% of earlier peak for 2 consecutive Flex turns)
    if new_streak >= 2:
        return (
            True,
            f"flex_thinking_depth_drop (thoughts={thoughts_tokens} < 35% of peak {peak_think_tokens} for {new_streak} consecutive Flex turns)",
            not has_function_calls,
            new_streak,
        )

    return (False, "", False, new_streak)


def _resolve_checkpoints_dir(checkpoints_dir: Path | str | None = None) -> Path:
    env_dir = os.environ.get("API_BRAIN_CHECKPOINTS_DIR")
    return Path(checkpoints_dir or env_dir or DEFAULT_CHECKPOINTS_DIR).expanduser()


def _validate_task_id(task_id: str) -> str:
    tid = (task_id or "").strip()
    if not _TASK_ID_RE.fullmatch(tid):
        raise ValueError(f"Invalid task_id '{task_id}'. Expected 1-64 alphanumeric/underscore/hyphen characters.")
    return tid


def _json_safe(obj: Any, max_str: int = 8000) -> Any:
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, bytes):
        return f"<bytes:{len(obj)}>"
    if isinstance(obj, str):
        if len(obj) > max_str:
            return obj[:max_str] + f"... [truncated {len(obj) - max_str} chars]"
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v, max_str=max_str) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x, max_str=max_str) for x in obj[:200]]
    return _json_safe(str(obj), max_str=max_str)


def _serialize_contents(contents: list[Any]) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for item in contents:
        role = str(getattr(item, "role", "user") or "user")
        parts_out: list[dict[str, Any]] = []
        for part in getattr(item, "parts", None) or []:
            if getattr(part, "thought", False):
                continue
            fc = getattr(part, "function_call", None)
            fr = getattr(part, "function_response", None)
            inline = getattr(part, "inline_data", None)
            txt = getattr(part, "text", None)
            if fc is not None:
                raw_args = getattr(fc, "args", None)
                args_dict = dict(raw_args) if isinstance(raw_args, dict) or raw_args else {}
                entry: dict[str, Any] = {
                    "type": "function_call",
                    "name": str(getattr(fc, "name", "")),
                    "args": _json_safe(args_dict, max_str=4000),
                }
                fc_id = getattr(fc, "id", None)
                if fc_id:
                    entry["id"] = str(fc_id)
                tsig = getattr(part, "thought_signature", None)
                if isinstance(tsig, (bytes, bytearray)) and tsig:
                    entry["thought_signature_b64"] = base64.b64encode(bytes(tsig)).decode("ascii")
                parts_out.append(entry)
            elif fr is not None:
                resp_val = getattr(fr, "response", None)
                entry = {
                    "type": "function_response",
                    "name": str(getattr(fr, "name", "")),
                    "response": _json_safe(resp_val, max_str=4000),
                }
                fr_id = getattr(fr, "id", None)
                if fr_id:
                    entry["id"] = str(fr_id)
                parts_out.append(entry)
            elif inline is not None:
                data = getattr(inline, "data", b"") or b""
                parts_out.append(
                    {
                        "type": "binary_placeholder",
                        "mime_type": str(getattr(inline, "mime_type", "application/octet-stream")),
                        "bytes": len(data),
                    }
                )
            elif txt is not None:
                parts_out.append({"type": "text", "text": _json_safe(str(txt), max_str=12000)})
        turns.append({"role": role, "parts": parts_out})
    return turns


def _build_context_digest(
    serialized_turns: list[dict[str, Any]],
    tool_history: list[dict[str, Any]],
    summary_text: str,
    max_chars: int = 40_000,
) -> str:
    lines: list[str] = []
    if summary_text.strip():
        lines.append("### Prior Wrap-Up Summary")
        lines.append(summary_text.strip())
        lines.append("")
    if tool_history:
        lines.append("### Prior Tool Actions")
        for idx, rec in enumerate(tool_history[-40:], 1):
            err_tag = " [ERROR]" if rec.get("is_error") else ""
            lines.append(f"{idx}. {rec.get('name')}({rec.get('args_preview', '')}){err_tag} -> {rec.get('result_preview', '')}")
        lines.append("")
    if serialized_turns:
        lines.append("### Prior Conversation Highlights")
        for idx, turn in enumerate(serialized_turns[-24:], 1):
            role = turn.get("role", "user")
            snippets: list[str] = []
            for p in turn.get("parts") or []:
                ptype = p.get("type")
                if ptype == "text" and p.get("text"):
                    snippets.append(str(p["text"])[:1500])
                elif ptype == "function_call":
                    snippets.append(f"CALL {p.get('name')}({json.dumps(p.get('args', {}), sort_keys=True)[:400]})")
                elif ptype == "function_response":
                    snippets.append(f"RESULT {p.get('name')}: {json.dumps(p.get('response', {}), default=str)[:600]}")
            if snippets:
                lines.append(f"[Turn {idx} • {role}] " + " | ".join(snippets))
    digest = "\n".join(lines)
    if len(digest) > max_chars:
        digest = digest[: max_chars - 60] + "\n... [checkpoint digest truncated]"
    return digest


def save_checkpoint(checkpoints_dir: Path, data: dict[str, Any], *, filename: str | None = None) -> Path:
    tid = _validate_task_id(str(data["task_id"]))
    checkpoints_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(checkpoints_dir, 0o700)
    except OSError:
        pass
    target_name = filename or f"{tid}.json"
    target = checkpoints_dir / target_name
    tmp = checkpoints_dir / f".{tid}.{uuid.uuid4().hex[:6]}.tmp"
    encoded = json.dumps(data, indent=2, ensure_ascii=False)
    tmp.write_text(encoded, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def load_checkpoint(checkpoints_dir: Path, task_id: str) -> dict[str, Any] | None:
    tid = _validate_task_id(task_id)
    target = checkpoints_dir / f"{tid}.json"
    if not target.exists() or not target.is_file():
        return None
    return json.loads(target.read_text(encoding="utf-8"))


def _build_resume_prompt(ckpt: dict[str, Any], follow_up_task: str, workspace: str) -> str:
    sections: list[str] = []
    if workspace:
        sections.append(f"Workspace directory: {workspace}")
    sections.append(
        "=== RESUMING CHECKPOINTED TASK ===\n"
        f"Resumed task_id: {ckpt.get('task_id')}\n"
        f"Prior stop_reason: {ckpt.get('stop_reason')}\n"
        f"Prior turns_run: {ckpt.get('turns_run', 0)}\n"
        f"Prior task_cost_usd: ${float(ckpt.get('task_cost_usd', 0.0)):.4f}\n"
        f"Mode: {ckpt.get('mode', 'full')}"
    )
    orig_task = str(ckpt.get("task") or "").strip()
    if orig_task:
        sections.append(f"### Original Task\n{orig_task}")
    digest = str(ckpt.get("context_summary") or "").strip()
    if not digest:
        digest = _build_context_digest(
            ckpt.get("conversation_turns") or [],
            ckpt.get("tool_history") or [],
            str(ckpt.get("summary") or ""),
        )
    prior_summaries = ckpt.get("prior_summaries") or []
    if prior_summaries:
        extra_sum_lines: list[str] = []
        for entry in prior_summaries[-3:]:
            s_txt = str(entry.get("summary") or "").strip()
            if s_txt and s_txt[:120] not in digest:
                extra_sum_lines.append(
                    f"[Segment {entry.get('segment', '?')} • stop={entry.get('stop_reason', '?')}]\n{s_txt[:4000]}"
                )
        if extra_sum_lines:
            sections.append("### Preserved Earlier Segment Summaries\n" + "\n\n".join(extra_sum_lines))
    if digest:
        sections.append(digest)
    follow = follow_up_task.strip()
    if follow:
        sections.append(f"### Continuation Instructions\n{follow}")
    else:
        sections.append(
            "### Continuation Instructions\n"
            "Continue seamlessly from the checkpoint above. Do NOT repeat already completed steps; "
            "verify current workspace state if needed and finish the remaining work cleanly."
        )
    return "\n\n".join(sections)


def _append_user_notice_to_contents(contents: list[types.Content], notice: str) -> None:
    """Append a user text notice while preserving strict user/model role alternation."""
    part = types.Part.from_text(text=notice)
    if contents and getattr(contents[-1], "role", "") == "user":
        existing_parts = list(getattr(contents[-1], "parts", None) or [])
        existing_parts.append(part)
        contents[-1] = types.Content(role="user", parts=existing_parts)
    else:
        contents.append(types.Content(role="user", parts=[part]))


def _build_early_stop_fallback_summary(
    *,
    stop_reason: str,
    task_id: str,
    turns_run: int,
    tool_calls_executed: int,
    tot_cost: float,
    task_budget_usd: float,
    tool_history: list[dict[str, Any]],
) -> str:
    reason_desc = {
        "task_budget_reached": f"per-task budget cap (${task_budget_usd:.2f}) was reached (spent ${tot_cost:.4f})",
        "daily_limit_reached_mid_task": "today's 100% global daily API spend limit was reached",
        "stuck_loop": "stuck-loop protection triggered after repeated identical or failing tool calls",
        "wall_timeout": "wall-clock timeout was reached",
        "safety_turn_fuse": "safety turn fuse was reached",
        "cancelled": "execution was cancelled by user or server shutdown",
        "api_error": "an unrecoverable API error occurred mid-task",
    }.get(stop_reason, stop_reason)

    lines = [
        f"Paused API execution after {turns_run} turn(s) and {tool_calls_executed} tool call(s) because {reason_desc}.",
    ]
    if tool_history:
        recent = ", ".join(f"{h['name']}" for h in tool_history[-6:])
        lines.append(f"Recent tool calls: {recent}.")
    if stop_reason == "daily_limit_reached_mid_task":
        lines.append(
            f"Checkpoint saved (`resume_task_id=\"{task_id}\"`). Complete any remaining steps on Ultra end-to-end "
            f"or bump today's daily limit and resume with `resume {task_id}`."
        )
    else:
        lines.append(f"Checkpoint saved. Resume from this exact state with `resume {task_id}` (`resume_task_id=\"{task_id}\"`).")
    return "\n".join(lines)


def run_api_brain_task(
    *,
    task: str = "",
    model_alias: str = "neon_xhigh",
    workspace: str = "",
    attachment_paths: list[str] | None = None,
    mode: str = "full",
    service_tier: str = "auto",
    task_budget_usd: float = DEFAULT_TASK_BUDGET_USD,
    max_wall_sec: float | None = None,
    max_turns: int = DEFAULT_MAX_TURNS,
    resume_task_id: str = "",
    conversation_id: str = "",
    ledger: SpendLedger | None = None,
    client: Any | None = None,
    checkpoints_dir: Path | str | None = None,
    cancel_event: Any | None = None,
    progress_callback: Any | None = None,
    task_id_override: str = "",
) -> dict[str, Any]:
    """Execute a task on Raw Paid Gemini API with tier overrides, Flex auto-upgrade, termination controls, checkpoints, and full/plan/verify modes."""
    led = ledger or SpendLedger()
    ckpt_dir = _resolve_checkpoints_dir(checkpoints_dir)

    # Validate budget & limits
    task_budget_val = float(task_budget_usd)
    if not math.isfinite(task_budget_val) or task_budget_val <= 0:
        raise ValueError("task_budget_usd must be a finite number > 0.")
    explicit_max_wall_sec: float | None = None
    if max_wall_sec is not None:
        explicit_max_wall_sec = float(max_wall_sec)
        if not math.isfinite(explicit_max_wall_sec) or explicit_max_wall_sec <= 0:
            raise ValueError("max_wall_sec must be a finite number > 0.")
    max_turns_clamped = max(1, min(MAX_TURNS_UPPER_BOUND, int(max_turns or DEFAULT_MAX_TURNS)))

    # Validate explicit arguments first
    req_mode = normalize_mode(mode)
    req_service_tier = normalize_service_tier(service_tier)
    # Validate model_alias (unless empty when resuming)
    if model_alias:
        resolve_model_profile(model_alias)

    resumed_from_id = ""
    ckpt: dict[str, Any] | None = None
    prior_turns_run = 0
    prior_task_cost_usd = 0.0
    prior_tool_history: list[dict[str, Any]] = []
    flex_upgraded_to_standard = False
    flex_upgrade_reason = ""

    if resume_task_id and resume_task_id.strip():
        try:
            resumed_from_id = _validate_task_id(resume_task_id)
        except ValueError as exc:
            return {"status": "checkpoint_not_found", "stop_reason": "checkpoint_not_found", "error": str(exc)}
        ckpt = load_checkpoint(ckpt_dir, resumed_from_id)
        if ckpt is None:
            return {
                "status": "checkpoint_not_found",
                "stop_reason": "checkpoint_not_found",
                "error": f"No checkpoint found for resume_task_id '{resumed_from_id}'.",
            }
        caller_explicit_tier = req_service_tier
        # Inherit checkpoint settings unless caller explicitly passed a non-default override
        if not workspace and ckpt.get("workspace"):
            workspace = str(ckpt["workspace"])
        if (not model_alias or model_alias == "neon_xhigh") and ckpt.get("model_alias"):
            model_alias = str(ckpt["model_alias"])
        if req_mode == "full" and ckpt.get("mode"):
            req_mode = normalize_mode(str(ckpt["mode"]))
        if req_service_tier == "auto" and ckpt.get("service_tier"):
            req_service_tier = normalize_service_tier(str(ckpt["service_tier"]))
        if caller_explicit_tier != "flex" and ckpt.get("flex_upgraded_to_standard"):
            prev_reason = str(ckpt.get("flex_upgrade_reason") or "")
            is_transient_only = prev_reason.startswith(TRANSIENT_FLEX_UPGRADE_PREFIXES)
            # Reset transient/queue-only Flex upgrades when resuming an explicit Flex checkpoint so Flex -50% resumes cleanly
            if not (req_service_tier == "flex" and is_transient_only):
                flex_upgraded_to_standard = True
                flex_upgrade_reason = prev_reason
        if attachment_paths is None and ckpt.get("attachment_paths"):
            attachment_paths = [str(p) for p in ckpt.get("attachment_paths") or [] if Path(str(p)).exists()]
        prior_turns_run = int(ckpt.get("turns_run") or 0)
        prior_task_cost_usd = float(ckpt.get("task_cost_usd") or 0.0)
        prior_tool_history = list(ckpt.get("tool_history") or [])
    elif not (task or "").strip():
        raise ValueError("Either 'task' or 'resume_task_id' must be provided.")

    active_mode = req_mode
    requested_tier = req_service_tier
    profile = resolve_model_profile(model_alias)
    model_id = profile["model_id"]
    thinking_level = profile["thinking_level"]
    profile_label = profile["label"]
    footer_profile_label = profile_label if active_mode == "full" else f"{profile_label} [{active_mode}]"

    system_instruction = get_system_instruction(active_mode)
    mode_tools = get_tools_for_mode(active_mode)
    allowed_tools = get_allowed_tool_names(active_mode)

    # Pre-flight daily spend throttle check (always enforces 100% hard cap regardless of service_tier!)
    initial_req_tier = "standard" if flex_upgraded_to_standard else requested_tier
    pre_dec = led.decide_tier(service_tier=initial_req_tier)
    if not pre_dec.allowed:
        footer = format_telemetry_footer(
            profile_label=footer_profile_label,
            tier_used="ultra_fallback",
            turns=0,
            think_tok=0,
            out_tok=0,
            uncached_in=0,
            cached_in=0,
            task_cost_usd=0.0,
            post_decision=led.decide_tier(),
            stopped_by_limit=True,
            conversation_id=conversation_id,
        )
        return {
            "status": "daily_limit_reached",
            "stop_reason": "daily_limit_reached",
            "fallback_to_ultra": True,
            "mode": active_mode,
            "model": profile_label,
            "requested_service_tier": requested_tier,
            "answer": "",
            "footer": footer,
            "message": "Daily API spend cap reached; execute this task using Ultra end-to-end and show the footer.",
        }

    caller_supplied_client = client
    resolved_api_key: str | None = None
    if caller_supplied_client is None:
        resolved_api_key = get_api_key()
        if not resolved_api_key:
            return {
                "status": "missing_api_key",
                "stop_reason": "missing_api_key",
                "fallback_to_ultra": True,
                "mode": active_mode,
                "model": profile_label,
                "message": (
                    "No Gemini API key found in macOS Keychain (service 'antigravity-api-brain-gemini'). "
                    "Store a Paid-tier AI Studio key in Keychain first."
                ),
            }

    task_id = _validate_task_id(task_id_override) if (task_id_override and task_id_override.strip()) else (resumed_from_id or uuid.uuid4().hex[:12])
    original_task = str(ckpt.get("task") or task).strip() if ckpt else task.strip()
    user_prompt_chars = len(original_task)

    if ckpt is not None:
        prompt_text = _build_resume_prompt(ckpt, follow_up_task=task, workspace=workspace)
    else:
        prompt_text = task.strip()
        if workspace:
            prompt_text = f"Workspace directory: {workspace}\n\n{prompt_text}"

    user_parts: list[types.Part] = [types.Part.from_text(text=prompt_text)]
    att_parts, effective_attachment_paths = _load_attachment_parts(attachment_paths, workspace=workspace)
    user_parts.extend(att_parts)
    contents: list[types.Content] = [types.Content(role="user", parts=user_parts)]

    tot_uncached_in = 0
    tot_cached_in = 0
    tot_out = 0
    tot_think = 0
    tot_cost = 0.0
    turns_run = 0
    last_tier = pre_dec.tier
    tiers_seen: list[str] = []
    cua_delegations = 0
    tool_calls_executed = 0
    final_text = ""
    stopped_by_limit = False
    stop_reason = "completed"
    tool_history: list[dict[str, Any]] = list(prior_tool_history)

    # Flex intelligence, latency stall & quality stumble state
    peak_think_tokens = 0
    low_think_flex_streak = 0
    flex_stumble_streak = 0
    flex_slow_turn_streak = 0

    # Stuck-loop detector state
    last_turn_call_sigs: tuple[tuple[str, str], ...] | None = None
    repeat_sig_streak = 0
    all_error_streak = 0
    error_sig_history: list[tuple[str, ...]] = []
    recovery_notices_sent = 0
    recovery_armed = False

    start_wall = time.monotonic()

    def _is_cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    def _effective_wall_sec(current_tier: str) -> float:
        if explicit_max_wall_sec is not None:
            return explicit_max_wall_sec
        if requested_tier == "flex" or current_tier == "flex" or ("flex" in tiers_seen):
            return float(DEFAULT_FLEX_MAX_WALL_SEC)
        return float(DEFAULT_MAX_WALL_SEC)

    def _compute_timeouts(tier_str: str, *, is_wrapup: bool = False) -> tuple[float, float]:
        """Return (idle_sec, server_turn_cap_sec) clamped to remaining wall-clock budget."""
        if is_wrapup:
            return (float(WRAPUP_STREAM_IDLE_SEC), float(WRAPUP_SERVER_TIMEOUT_SEC))
        idle_base = float(FLEX_STREAM_IDLE_SEC if tier_str == "flex" else STANDARD_STREAM_IDLE_SEC)
        turn_base = float(FLEX_SERVER_TIMEOUT_SEC if tier_str == "flex" else STANDARD_SERVER_TIMEOUT_SEC)
        rem_wall = _effective_wall_sec(tier_str) - (time.monotonic() - start_wall)
        turn_cap = max(float(MIN_HTTP_TIMEOUT_SEC), min(turn_base, rem_wall + 2.0))
        idle_cap = max(float(MIN_HTTP_TIMEOUT_SEC), min(idle_base, turn_cap))
        return (idle_cap, turn_cap)

    def _emit_progress(phase: str, **extra: Any) -> None:
        if progress_callback is None:
            return
        payload = {
            "task_id": task_id,
            "phase": phase,
            "turns_run": turns_run,
            "active_service_tier": last_tier,
            "flex_upgraded_to_standard": flex_upgraded_to_standard,
            "tool_calls_so_far": tool_calls_executed,
            "cost_so_far_usd": round(tot_cost, 4),
            "tokens_so_far": {
                "uncached_input": tot_uncached_in,
                "cached_input": tot_cached_in,
                "thinking": tot_think,
                "visible_output": tot_out,
            },
            "elapsed_sec": round(time.monotonic() - start_wall, 1),
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        payload.update(extra)
        try:
            progress_callback(payload)
        except Exception:
            pass

    def _make_config(
        tier_str: str,
        allow_tools: bool,
        *,
        max_output_tokens: int = 65536,
        streaming: bool = True,
    ) -> tuple[types.GenerateContentConfig, float, float]:
        # Keep `tools=mode_tools` identical on wrap-up to preserve Gemini's 95% implicit prompt cache prefix;
        # disable tool invocation via FunctionCallingConfigMode.NONE and lower wrap-up thinking to LOW.
        idle_sec, server_cap_sec = _compute_timeouts(tier_str, is_wrapup=not allow_tools)
        http_timeout_ms = max(1000, int(math.ceil((idle_sec if streaming else server_cap_sec) * 1000.0)))
        server_timeout_hdr = str(max(1, int(math.ceil(server_cap_sec))))
        eff_thinking = "low" if not allow_tools else thinking_level
        tool_cfg = (
            None
            if allow_tools
            else types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE,
                )
            )
        )
        cfg = types.GenerateContentConfig(
            http_options=types.HttpOptions(
                timeout=http_timeout_ms,
                headers={"X-Server-Timeout": server_timeout_hdr},
            ),
            system_instruction=system_instruction,
            tools=mode_tools,
            tool_config=tool_cfg,
            service_tier=_service_tier_enum(tier_str),
            thinking_config=types.ThinkingConfig(
                thinking_level=_thinking_level_enum(eff_thinking),
                include_thoughts=streaming,
            ),
            max_output_tokens=max_output_tokens,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        return cfg, idle_sec, server_cap_sec

    def _run_single_attempt(
        *,
        active_tier: str,
        allow_tools: bool,
        max_output_tokens: int,
        attempt_num: int,
        turn_num: int,
    ) -> tuple[Any | None, Exception | None, float, float]:
        """Execute one API attempt (async streaming with instant watchdog when available, sync stream/fallback otherwise).

        Returns: (response, error, total_elapsed_sec, ttfc_sec)
        """
        owns_client = caller_supplied_client is None
        attempt_client = genai.Client(api_key=resolved_api_key) if owns_client else caller_supplied_client
        aio_obj = getattr(attempt_client, "aio", None)
        aio_models = getattr(aio_obj, "models", None) if aio_obj is not None else None
        use_async_stream = aio_models is not None and hasattr(aio_models, "generate_content_stream")
        use_sync_stream = (not use_async_stream) and hasattr(
            getattr(attempt_client, "models", None), "generate_content_stream"
        )
        use_stream = use_async_stream or use_sync_stream

        cfg, idle_sec, turn_cap_sec = _make_config(
            active_tier,
            allow_tools=allow_tools,
            max_output_tokens=max_output_tokens,
            streaming=use_stream,
        )

        t0 = time.monotonic()
        if not use_stream:
            try:
                resp = attempt_client.models.generate_content(
                    model=model_id,
                    contents=contents,
                    config=cfg,
                )
                el = max(0.0, time.monotonic() - t0)
                return resp, None, el, el
            except Exception as exc:
                el = max(0.0, time.monotonic() - t0)
                return None, exc, el, el
            finally:
                if owns_client:
                    try:
                        attempt_client.close()
                    except Exception:
                        pass

        state = {
            "last_chunk_mono": t0,
            "watchdog_reason": "",
            "chunks_received": 0,
            "thought_chars": 0,
            "output_chars": 0,
            "ttfc_sec": None,
            "last_emit_mono": 0.0,
        }
        chunks: list[Any] = []

        def _record_chunk(chunk: Any) -> None:
            now_m = time.monotonic()
            state["last_chunk_mono"] = now_m
            if state["ttfc_sec"] is None:
                state["ttfc_sec"] = max(0.0, now_m - t0)
            chunks.append(chunk)
            state["chunks_received"] += 1
            cands = getattr(chunk, "candidates", None) or []
            if cands:
                c_content = getattr(cands[0], "content", None)
                for part in getattr(c_content, "parts", None) or []:
                    ptxt = getattr(part, "text", None)
                    if ptxt:
                        if getattr(part, "thought", False):
                            state["thought_chars"] += len(ptxt)
                        else:
                            state["output_chars"] += len(ptxt)
            if state["last_emit_mono"] == 0.0 or (now_m - state["last_emit_mono"]) >= STREAM_PROGRESS_INTERVAL_SEC:
                state["last_emit_mono"] = now_m
                _emit_progress(
                    "streaming",
                    turn=turn_num,
                    attempt=attempt_num,
                    active_service_tier=active_tier,
                    chunks_received=state["chunks_received"],
                    thought_chars=state["thought_chars"],
                    output_chars=state["output_chars"],
                    last_chunk_at_utc=datetime.now(timezone.utc).isoformat(),
                )

        def _finalize_stream_chunks() -> tuple[Any | None, Exception | None]:
            if state["watchdog_reason"] == "cancelled" or _is_cancelled():
                return None, RuntimeError("Task cancelled.")
            if state["watchdog_reason"] in ("idle_timeout", "turn_timeout"):
                el_wd = max(0.0, time.monotonic() - t0)
                return None, TimeoutError(
                    f"Stream {state['watchdog_reason']} after {el_wd:.1f}s (chunks={state['chunks_received']})"
                )
            merged = _merge_stream_chunks(chunks)
            fcs_m = _extract_function_calls(merged)
            fr_m = _extract_finish_reason(merged)
            if not fcs_m and fr_m in ("", "NONE", "FINISH_REASON_UNSPECIFIED"):
                return None, StreamIncompleteError(
                    f"Stream ended cleanly without finish_reason after {state['chunks_received']} chunk(s)."
                )
            return merged, None

        if use_async_stream:
            async def _async_stream_driver() -> tuple[Any | None, Exception | None]:
                async def _consume() -> None:
                    stream_obj = await aio_models.generate_content_stream(
                        model=model_id,
                        contents=contents,
                        config=cfg,
                    )
                    async for ch in stream_obj:
                        _record_chunk(ch)
                        if _is_cancelled():
                            state["watchdog_reason"] = "cancelled"
                            return

                async def _watch(main_task: asyncio.Task[None]) -> None:
                    while not main_task.done():
                        now_m = time.monotonic()
                        if _is_cancelled():
                            state["watchdog_reason"] = "cancelled"
                            main_task.cancel()
                            return
                        if (now_m - state["last_chunk_mono"]) >= idle_sec:
                            state["watchdog_reason"] = "idle_timeout"
                            main_task.cancel()
                            return
                        if (now_m - t0) >= turn_cap_sec:
                            state["watchdog_reason"] = "turn_timeout"
                            main_task.cancel()
                            return
                        await asyncio.sleep(0.1)

                main_task = asyncio.create_task(_consume())
                wd_task = asyncio.create_task(_watch(main_task))
                try:
                    await main_task
                    return _finalize_stream_chunks()
                except asyncio.CancelledError:
                    wd_reason = state["watchdog_reason"]
                    if wd_reason == "cancelled" or _is_cancelled():
                        return None, RuntimeError("Task cancelled.")
                    el_wd = max(0.0, time.monotonic() - t0)
                    return None, TimeoutError(
                        f"Stream {wd_reason or 'cancelled'} after {el_wd:.1f}s (chunks={state['chunks_received']})"
                    )
                except Exception as exc:
                    wd_reason = state["watchdog_reason"]
                    if wd_reason == "cancelled" or _is_cancelled():
                        return None, RuntimeError("Task cancelled.")
                    if wd_reason in ("idle_timeout", "turn_timeout"):
                        el_wd = max(0.0, time.monotonic() - t0)
                        return None, TimeoutError(
                            f"Stream {wd_reason} after {el_wd:.1f}s (chunks={state['chunks_received']}): {exc}"
                        )
                    return None, exc
                finally:
                    wd_task.cancel()
                    try:
                        await wd_task
                    except BaseException:
                        pass
                    if owns_client:
                        aclose_fn = getattr(aio_obj, "aclose", None)
                        if callable(aclose_fn):
                            try:
                                await aclose_fn()
                            except Exception:
                                pass
                        close_fn = getattr(attempt_client, "close", None)
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass

            def _run_coro() -> tuple[Any | None, Exception | None]:
                return asyncio.run(_async_stream_driver())

            try:
                asyncio.get_running_loop()
                has_loop = True
            except RuntimeError:
                has_loop = False

            if not has_loop:
                resp, err = _run_coro()
            else:
                res_box: dict[str, Any] = {}

                def _thread_runner() -> None:
                    try:
                        res_box["val"] = _run_coro()
                    except Exception as exc:
                        res_box["val"] = (None, exc)

                th = threading.Thread(target=_thread_runner, daemon=True)
                th.start()
                th.join()
                resp, err = res_box.get("val", (None, RuntimeError("Async stream runner failed.")))

            total_el = max(0.0, time.monotonic() - t0)
            eff_ttfc = state["ttfc_sec"] if state["ttfc_sec"] is not None else total_el
            return resp, err, total_el, eff_ttfc

        # Sync streaming path (used by lightweight synchronous mock clients in tests)
        err: Exception | None = None
        resp: Any | None = None
        try:
            stream_iter = attempt_client.models.generate_content_stream(
                model=model_id,
                contents=contents,
                config=cfg,
            )
            for chunk in stream_iter:
                _record_chunk(chunk)
                now_m = time.monotonic()
                if _is_cancelled():
                    state["watchdog_reason"] = "cancelled"
                    break
                if (now_m - t0) >= turn_cap_sec:
                    state["watchdog_reason"] = "turn_timeout"
                    break
            resp, err = _finalize_stream_chunks()
        except Exception as exc:
            if _is_cancelled():
                err = RuntimeError("Task cancelled.")
            else:
                err = exc

        total_el = max(0.0, time.monotonic() - t0)
        eff_ttfc = state["ttfc_sec"] if state["ttfc_sec"] is not None else total_el
        return resp, err, total_el, eff_ttfc

    def _call_with_retry(
        *,
        active_tier: str,
        allow_tools: bool,
        max_output_tokens: int,
        turn_num: int,
    ) -> tuple[Any | None, Exception | None, float, float]:
        resp = None
        err: Exception | None = None
        call_elapsed = 0.0
        ttfc_sec = 0.0
        for attempt in range(2):
            if _is_cancelled():
                err = RuntimeError("Task cancelled.")
                break
            resp, err, call_elapsed, ttfc_sec = _run_single_attempt(
                active_tier=active_tier,
                allow_tools=allow_tools,
                max_output_tokens=max_output_tokens,
                attempt_num=attempt + 1,
                turn_num=turn_num,
            )
            if err is None:
                break
            if _is_cancelled():
                break
            # On Flex queue timeout, skip a second Flex wait so caller upgrades to Standard immediately
            if active_tier == "flex" and _is_timeout_error(err):
                break
            if attempt == 0 and _is_transient_api_error(err):
                _emit_progress(
                    "retrying_api",
                    turn=turn_num,
                    attempt=2,
                    active_service_tier=active_tier,
                    error=str(err)[:160],
                )
                if RETRY_BACKOFF_SEC > 0:
                    if cancel_event is not None:
                        cancel_event.wait(RETRY_BACKOFF_SEC)
                    else:
                        time.sleep(RETRY_BACKOFF_SEC)
                continue
            break
        return resp, err, call_elapsed, ttfc_sec

    def _invoke_with_flex_reliability_upgrade(
        tier_str: str,
        *,
        allow_tools: bool,
        max_output_tokens: int = 65536,
        turn_num: int = 0,
    ) -> tuple[Any | None, Exception | None, str]:
        nonlocal flex_upgraded_to_standard, flex_upgrade_reason, last_tier, flex_slow_turn_streak
        active = tier_str
        last_tier = active
        if active not in tiers_seen:
            tiers_seen.append(active)
        resp, err, _call_elapsed, ttfc_sec = _call_with_retry(
            active_tier=active,
            allow_tools=allow_tools,
            max_output_tokens=max_output_tokens,
            turn_num=turn_num,
        )
        if err is not None and not _is_cancelled() and active == "flex" and _is_transient_api_error(err) and not flex_upgraded_to_standard:
            # Auto-upgrade from Flex -> Standard on transient reliability/queue-timeout degradation (if daily cap < 100%)
            if led.decide_tier(service_tier="standard").allowed:
                reason_prefix = "flex_queue_stall_timeout" if _is_timeout_error(err) else "flex_transient_error"
                flex_upgraded_to_standard = True
                flex_upgrade_reason = f"{reason_prefix}: {str(err)[:160]}"
                flex_slow_turn_streak = 0
                active = "standard"
                last_tier = active
                if active not in tiers_seen:
                    tiers_seen.append(active)
                _emit_progress(
                    "upgrading_flex_to_standard",
                    turn=turn_num,
                    attempt=1,
                    active_service_tier=active,
                    reason=flex_upgrade_reason[:160],
                )
                resp, err, _, _ = _call_with_retry(
                    active_tier=active,
                    allow_tools=allow_tools,
                    max_output_tokens=max_output_tokens,
                    turn_num=turn_num,
                )
        elif err is None and active == "flex" and allow_tools and not flex_upgraded_to_standard:
            # Measure time-to-first-chunk (TTFC) rather than total stream elapsed so healthy long Flex streams don't false-trigger
            if ttfc_sec >= float(FLEX_SLOW_TURN_SEC):
                flex_slow_turn_streak += 1
            else:
                flex_slow_turn_streak = 0
            if flex_slow_turn_streak >= 2 and led.decide_tier(service_tier="standard").allowed:
                flex_upgraded_to_standard = True
                flex_upgrade_reason = (
                    f"flex_queue_latency_stall ({flex_slow_turn_streak} consecutive Flex turns TTFC >= {FLEX_SLOW_TURN_SEC:.0f}s)"
                )
        return resp, err, active

    def _record_turn_usage(response_obj: Any, actual_tier: str) -> tuple[int, int, int, float]:
        nonlocal turns_run, tot_uncached_in, tot_cached_in, tot_out, tot_think, tot_cost, last_tier
        turns_run += 1
        last_tier = actual_tier
        if actual_tier not in tiers_seen:
            tiers_seen.append(actual_tier)

        um = getattr(response_obj, "usage_metadata", None)
        p_tok = int(getattr(um, "prompt_token_count", 0) or 0) if um else 0
        c_tok = int(getattr(um, "cached_content_token_count", 0) or 0) if um else 0
        cand_tok = int(getattr(um, "candidates_token_count", 0) or 0) if um else 0
        th_tok = int(getattr(um, "thoughts_token_count", 0) or 0) if um else 0
        tu_tok = int(getattr(um, "tool_use_prompt_token_count", 0) or 0) if um else 0
        t_tok = int(getattr(um, "total_token_count", 0) or 0) if um else 0

        turn_cost, unc_in, cac_in, billed_out = compute_turn_cost_usd(
            model_id=model_id,
            tier=actual_tier,
            prompt_tokens=p_tok,
            cached_tokens=c_tok,
            candidates_tokens=cand_tok,
            thoughts_tokens=th_tok,
            total_tokens=t_tok,
            tool_use_prompt_tokens=tu_tok,
        )
        vis_out = max(0, billed_out - th_tok)

        led.record_call(
            task_id=task_id,
            turn_idx=prior_turns_run + turns_run,
            model_id=model_id,
            thinking_level=thinking_level,
            service_tier=actual_tier,
            uncached_in_tokens=unc_in,
            cached_in_tokens=cac_in,
            output_tokens=vis_out,
            thoughts_tokens=th_tok,
            cost_usd=turn_cost,
            task_preview=original_task[:160],
            conversation_id=conversation_id,
        )

        tot_uncached_in += unc_in
        tot_cached_in += cac_in
        tot_out += vis_out
        tot_think += th_tok
        tot_cost += turn_cost
        return (p_tok, th_tok, vis_out, turn_cost)

    def _compute_tier_for_footer() -> str:
        if flex_upgraded_to_standard:
            return "flex_to_standard"
        if "standard" in tiers_seen and "flex" in tiers_seen:
            return "flex_to_standard" if tiers_seen[-1] == "standard" else "standard_to_flex"
        return last_tier

    def _persist_task_checkpoint(*, stop_reason_val: str, summary_text: str) -> Path:
        now_iso = datetime.now(timezone.utc).isoformat()
        serialized_turns = _serialize_contents(contents)
        prior_summaries: list[dict[str, Any]] = list(ckpt.get("prior_summaries") or []) if ckpt else []
        prev_resume_count = int(ckpt.get("resume_count", 0)) if ckpt else 0

        if ckpt is not None:
            # Archive previous segment before updating <task_id>.json so no history is ever destroyed
            prev_seg = prev_resume_count + 1
            save_checkpoint(ckpt_dir, ckpt, filename=f"{task_id}.seg{prev_seg}.json")
            prev_sum = str(ckpt.get("summary") or "").strip()
            if prev_sum and (not prior_summaries or prior_summaries[-1].get("summary") != prev_sum):
                prior_summaries.append(
                    {
                        "segment": prev_seg,
                        "turns_run": prior_turns_run,
                        "stop_reason": ckpt.get("stop_reason"),
                        "updated_at_utc": ckpt.get("updated_at_utc"),
                        "summary": prev_sum,
                    }
                )
            combined_turns = (list(ckpt.get("conversation_turns") or []) + serialized_turns)[-160:]
        else:
            combined_turns = serialized_turns[-160:]

        context_summary = _build_context_digest(combined_turns, tool_history, summary_text)
        ckpt_payload: dict[str, Any] = {
            "version": 2,
            "task_id": task_id,
            "resume_count": (prev_resume_count + 1) if ckpt is not None else 0,
            "created_at_utc": str(ckpt.get("created_at_utc") if ckpt else now_iso),
            "updated_at_utc": now_iso,
            "task": original_task,
            "model_alias": model_alias,
            "model_id": model_id,
            "mode": active_mode,
            "service_tier": requested_tier,
            "flex_upgraded_to_standard": flex_upgraded_to_standard,
            "flex_upgrade_reason": flex_upgrade_reason,
            "workspace": workspace,
            "attachment_paths": effective_attachment_paths,
            "task_cost_usd": round(prior_task_cost_usd + tot_cost, 6),
            "turns_run": prior_turns_run + turns_run,
            "tool_calls": int(ckpt.get("tool_calls", 0) if ckpt else 0) + tool_calls_executed,
            "stop_reason": stop_reason_val,
            "summary": summary_text,
            "prior_summaries": prior_summaries[-10:],
            "context_summary": context_summary,
            "tool_history": tool_history[-120:],
            "conversation_turns": combined_turns,
        }
        return save_checkpoint(ckpt_dir, ckpt_payload)

    def _api_error_response(err: Exception) -> dict[str, Any]:
        err_ckpt_path: Path | None = None
        err_summary = final_text
        if turns_run > 0 or ckpt is not None:
            if not err_summary:
                err_summary = _build_early_stop_fallback_summary(
                    stop_reason="api_error",
                    task_id=task_id,
                    turns_run=turns_run,
                    tool_calls_executed=tool_calls_executed,
                    tot_cost=tot_cost,
                    task_budget_usd=task_budget_val,
                    tool_history=tool_history,
                )
                if ckpt is not None and str(ckpt.get("summary") or "").strip():
                    err_summary = (
                        f"{err_summary}\n\n### Preserved Prior Checkpoint Summary\n"
                        f"{str(ckpt['summary']).strip()}"
                    )
            err_ckpt_path = _persist_task_checkpoint(stop_reason_val="api_error", summary_text=err_summary)

        post_dec_err = led.decide_tier()
        footer_err = format_telemetry_footer(
            profile_label=footer_profile_label,
            tier_used=_compute_tier_for_footer(),
            turns=turns_run,
            think_tok=tot_think,
            out_tok=tot_out,
            uncached_in=tot_uncached_in,
            cached_in=tot_cached_in,
            task_cost_usd=tot_cost,
            post_decision=post_dec_err,
            conversation_id=conversation_id,
        )
        _emit_progress("finished", stop_reason="api_error", error=str(err))
        payload_err: dict[str, Any] = {
            "status": "api_error",
            "stop_reason": "api_error",
            "task_id": task_id,
            "error": str(err),
            "mode": active_mode,
            "turns": turns_run,
            "flex_upgraded_to_standard": flex_upgraded_to_standard,
            "flex_upgrade_reason": flex_upgrade_reason,
            "footer": footer_err,
            "partial_answer": err_summary,
        }
        if err_ckpt_path is not None:
            payload_err["resume_task_id"] = task_id
            payload_err["checkpoint_path"] = str(err_ckpt_path)
        return payload_err

    _emit_progress("starting", turn=0, model=profile_label, mode=active_mode)

    for turn in range(1, max_turns_clamped + 1):
        # Pre-turn guard checks
        if _is_cancelled():
            stop_reason = "cancelled"
            break
        eff_req_tier = "standard" if flex_upgraded_to_standard else requested_tier
        dec = led.decide_tier(service_tier=eff_req_tier)
        if not dec.allowed:
            stopped_by_limit = True
            stop_reason = "daily_limit_reached_mid_task"
            break
        if tot_cost >= task_budget_val - 1e-9:
            stop_reason = "task_budget_reached"
            break
        if turn > 1 and (time.monotonic() - start_wall) >= _effective_wall_sec(dec.tier):
            stop_reason = "wall_timeout"
            break

        _emit_progress("calling_api", turn=turn, attempt=1, active_service_tier=dec.tier)
        response, last_err, active_tier = _invoke_with_flex_reliability_upgrade(
            dec.tier,
            allow_tools=True,
            turn_num=turn,
        )
        if last_err is not None or response is None:
            if _is_cancelled():
                stop_reason = "cancelled"
                break
            return _api_error_response(last_err or RuntimeError("Empty API response"))

        p_tok, th_tok, vis_out_tok, turn_cost = _record_turn_usage(response, active_tier)
        fcs = _extract_function_calls(response)
        vis_text = _extract_visible_text(response)
        finish_reason = _extract_finish_reason(response)
        _emit_progress(
            "api_responded",
            turn=turn,
            active_service_tier=active_tier,
            thoughts_tokens=th_tok,
            visible_output_tokens=vis_out_tok,
            turn_cost_usd=round(turn_cost, 4),
            tool_calls_in_turn=len(fcs),
        )

        # Flex diminished-intelligence detection
        if active_tier == "flex" and not flex_upgraded_to_standard and not _is_cancelled():
            degraded, degrade_reason, rerun_final, low_think_flex_streak = _check_flex_diminished_intelligence(
                thinking_level=thinking_level,
                prompt_tokens=p_tok,
                thoughts_tokens=th_tok,
                has_function_calls=bool(fcs),
                visible_text=vis_text,
                finish_reason=finish_reason,
                peak_think_tokens=peak_think_tokens,
                low_think_flex_streak=low_think_flex_streak,
                turns_run=prior_turns_run + turns_run,
                user_prompt_chars=user_prompt_chars,
                has_attachments=bool(effective_attachment_paths),
            )
            peak_think_tokens = max(peak_think_tokens, th_tok)
            if degraded:
                flex_upgraded_to_standard = True
                flex_upgrade_reason = degrade_reason
                if rerun_final:
                    retry_dec = led.decide_tier(service_tier="standard")
                    if not retry_dec.allowed:
                        stopped_by_limit = True
                        stop_reason = "daily_limit_reached_mid_task"
                        final_text = vis_text
                        break
                    # Re-run this final turn once on Standard without polluting contents with the bad Flex response
                    response2, last_err2, active_tier2 = _invoke_with_flex_reliability_upgrade(
                        "standard",
                        allow_tools=True,
                        turn_num=turn,
                    )
                    if last_err2 is not None or response2 is None:
                        if _is_cancelled():
                            stop_reason = "cancelled"
                            break
                        return _api_error_response(last_err2 or RuntimeError("Empty API response on Standard retry"))
                    _p2, th2, _v2, _c2 = _record_turn_usage(response2, active_tier2)
                    peak_think_tokens = max(peak_think_tokens, th2)
                    response = response2
                    active_tier = active_tier2
                    fcs = _extract_function_calls(response)
                    vis_text = _extract_visible_text(response)
        else:
            peak_think_tokens = max(peak_think_tokens, th_tok)

        cands = getattr(response, "candidates", None) or []
        if cands and getattr(cands[0], "content", None):
            contents.append(_strip_unsigned_thoughts_for_history(cands[0].content))

        if not fcs:
            final_text = vis_text
            stop_reason = "completed"
            break

        # Execute local tools (strictly enforcing mode allowlist, wall-clock bounds, cancellation & 1:1 response parity)
        fn_resp_parts: list[types.Part] = []
        turn_sigs: list[tuple[str, str]] = []
        turn_results: list[Any] = []
        turn_err_sigs: list[str] = []
        mid_batch_stop: str | None = None

        for fc in fcs:
            fname = str(getattr(fc, "name", "") or "")
            fc_id = getattr(fc, "id", None)
            raw_args = getattr(fc, "args", None)
            fargs = dict(raw_args) if isinstance(raw_args, dict) or raw_args else {}
            turn_sigs.append(_canonical_call_sig(fname, fargs))

            rem_wall = _effective_wall_sec(active_tier) - (time.monotonic() - start_wall)
            if _is_cancelled() or mid_batch_stop == "cancelled":
                mid_batch_stop = "cancelled"
                result: dict[str, Any] = {
                    "skipped": True,
                    "cancelled": True,
                    "error": "Skipped tool because execution was cancelled.",
                }
            elif rem_wall <= 1.0 or mid_batch_stop == "wall_timeout":
                mid_batch_stop = "wall_timeout"
                result = {
                    "skipped": True,
                    "error": "Skipped tool because wall-clock timeout was reached.",
                }
            else:
                tool_calls_executed += 1
                _emit_progress("running_tool", turn=turn, tool_name=fname)
                if fname not in allowed_tools:
                    result = {
                        "error": f"Tool '{fname}' is disabled in mode='{active_mode}'. Allowed tools: {sorted(allowed_tools)}."
                    }
                elif fname == "cua_driver_call" and active_mode in ("plan", "verify"):
                    subtool = str(fargs.get("tool") or "").strip()
                    if subtool not in READ_ONLY_CUA_DRIVER_TOOLS:
                        result = {
                            "error": (
                                f"cua_driver_call tool '{subtool}' is not read-only and is blocked in mode='{active_mode}'. "
                                f"Allowed read-only tools: {sorted(READ_ONLY_CUA_DRIVER_TOOLS)}."
                            )
                        }
                    else:
                        try:
                            result = execute_tool(
                                fname,
                                fargs,
                                workspace=workspace,
                                max_timeout_sec=max(1.0, rem_wall),
                                cancel_event=cancel_event,
                            )
                        except Exception as exc:
                            result = {"error": f"Unhandled tool exception ({fname}): {exc}"}
                else:
                    if fname == "delegate_cua_to_ultra":
                        cua_delegations += 1
                    try:
                        result = execute_tool(
                            fname,
                            fargs,
                            workspace=workspace,
                            max_timeout_sec=max(1.0, rem_wall),
                            cancel_event=cancel_event,
                        )
                    except Exception as exc:
                        result = {"error": f"Unhandled tool exception ({fname}): {exc}"}

                if isinstance(result, dict) and result.get("cancelled"):
                    mid_batch_stop = "cancelled"
                _emit_progress("tool_done", turn=turn, tool_name=fname, is_error=_is_tool_error(result))

            is_err = _is_tool_error(result)
            if is_err:
                esig = _tool_error_sig(fname, result)
                if esig:
                    turn_err_sigs.append(esig)
            turn_results.append(result)
            tool_history.append(
                {
                    "turn": prior_turns_run + turns_run,
                    "name": fname,
                    "args_preview": json.dumps(_json_safe(fargs, max_str=200), sort_keys=True)[:240],
                    "is_error": is_err,
                    "result_preview": json.dumps(_json_safe(result, max_str=200), default=str)[:240],
                }
            )
            fn_resp_parts.append(
                types.Part.from_function_response(name=fname, response={"result": result}, id=fc_id)
            )

        if mid_batch_stop is not None:
            contents.append(types.Content(role="user", parts=fn_resp_parts))
            stop_reason = mid_batch_stop
            break

        turn_sigs_tuple = tuple(turn_sigs)
        is_duplicate_turn = last_turn_call_sigs is not None and turn_sigs_tuple == last_turn_call_sigs
        if is_duplicate_turn:
            repeat_sig_streak += 1
        else:
            repeat_sig_streak = 1
        last_turn_call_sigs = turn_sigs_tuple

        turn_had_any_error = any(_is_tool_error(r) for r in turn_results)
        turn_all_errors = bool(turn_results) and all(_is_tool_error(r) for r in turn_results)
        if turn_all_errors:
            all_error_streak += 1
            error_sig_history.append(tuple(turn_err_sigs))
        else:
            all_error_streak = 0

        # Flex signal (c): 2 consecutive Flex turns with tool errors or stuck duplicate calls
        if active_tier == "flex" and not flex_upgraded_to_standard:
            if turn_had_any_error or is_duplicate_turn:
                flex_stumble_streak += 1
            else:
                flex_stumble_streak = 0
            if flex_stumble_streak >= 2:
                flex_upgraded_to_standard = True
                flex_upgrade_reason = (
                    "flex_quality_stumble (2 consecutive Flex turns with tool errors or duplicate calls)"
                )

        # Stuck-loop detection:
        # - Exact same call signature repeats 3 times in a row, OR 4 consecutive turns have all-error tool results
        # - Inject ONE recovery system notice; if it repeats/errors again on the following turn, stop cleanly
        stuck_loop_triggered = False
        if recovery_armed:
            if is_duplicate_turn or turn_all_errors:
                stuck_loop_triggered = True
            else:
                # Forward progress resumed after recovery notice!
                recovery_armed = False
        elif repeat_sig_streak >= 3 or all_error_streak >= 4:
            if recovery_notices_sent == 0:
                recovery_notices_sent += 1
                recovery_armed = True
                if repeat_sig_streak >= 3:
                    loop_desc = "repeated the exact same tool call(s) 3 times in a row"
                else:
                    loop_desc = "hit all-error tool results for 4 consecutive turns without forward progress"
                fn_resp_parts.append(
                    types.Part.from_text(
                        text=(
                            f"[System notice: Stuck-loop warning — you have {loop_desc}. "
                            "You MUST immediately change approach, inspect a different artifact or strategy, "
                            "or stop calling tools and summarize your findings. Repeating or failing again "
                            "on the next turn will pause execution.]"
                        )
                    )
                )
            else:
                stuck_loop_triggered = True

        contents.append(types.Content(role="user", parts=fn_resp_parts))

        # Post-turn stop checks
        if _is_cancelled():
            stop_reason = "cancelled"
            break
        if stuck_loop_triggered:
            stop_reason = "stuck_loop"
            break
        if not led.decide_tier().allowed:
            stopped_by_limit = True
            stop_reason = "daily_limit_reached_mid_task"
            break
        if tot_cost >= task_budget_val - 1e-9:
            stop_reason = "task_budget_reached"
            break
        if (time.monotonic() - start_wall) >= _effective_wall_sec(active_tier):
            stop_reason = "wall_timeout"
            break
        if turn == max_turns_clamped:
            stop_reason = "safety_turn_fuse"
            break

    # Early-stop wrap-up turn + non-destructive resumable checkpointing (N4: always allow cheap wrap-up on budget stop)
    checkpoint_path: Path | None = None
    if stop_reason in EARLY_STOP_REASONS:
        pre_wrap_dec = led.decide_tier()
        within_wrapup_daily_grace = pre_wrap_dec.allowed or (
            turns_run > 0
            and pre_wrap_dec.spent_today_usd < (pre_wrap_dec.effective_limit_usd + WRAPUP_DAILY_GRACE_USD) - 1e-9
        )
        can_run_wrapup = (
            stop_reason != "cancelled"
            and not _is_cancelled()
            and turns_run > 0
            and within_wrapup_daily_grace
        )
        if can_run_wrapup:
            _emit_progress("wrapup", stop_reason=stop_reason)
            wrapup_notice = (
                f"[System notice: Stopping early due to '{stop_reason}'. Tools are now disabled. "
                "Provide a concise, factual summary of all verified findings so far, current workspace state, "
                f"and exact remaining steps. Include resume_task_id='{task_id}'.]"
            )
            _append_user_notice_to_contents(contents, wrapup_notice)
            wrap_req_tier = "standard" if flex_upgraded_to_standard else requested_tier
            wrap_dec = led.decide_tier(service_tier=wrap_req_tier)
            if wrap_dec.allowed:
                eff_wrap_tier = wrap_dec.tier
            elif within_wrapup_daily_grace:
                eff_wrap_tier = "standard" if (flex_upgraded_to_standard or requested_tier == "standard") else "flex"
            else:
                eff_wrap_tier = ""

            if eff_wrap_tier:
                wrap_max_out = (
                    WRAPUP_BUDGET_MAX_OUTPUT_TOKENS
                    if stop_reason in ("task_budget_reached", "daily_limit_reached_mid_task")
                    else WRAPUP_MAX_OUTPUT_TOKENS
                )
                w_resp, w_err, w_tier = _invoke_with_flex_reliability_upgrade(
                    eff_wrap_tier,
                    allow_tools=False,
                    max_output_tokens=wrap_max_out,
                    turn_num=turns_run + 1,
                )
                if w_err is None and w_resp is not None:
                    _record_turn_usage(w_resp, w_tier)
                    w_cands = getattr(w_resp, "candidates", None) or []
                    if w_cands and getattr(w_cands[0], "content", None):
                        contents.append(_strip_unsigned_thoughts_for_history(w_cands[0].content))
                    w_text = _extract_visible_text(w_resp)
                    if w_text:
                        final_text = w_text

        if not final_text:
            final_text = _build_early_stop_fallback_summary(
                stop_reason=stop_reason,
                task_id=task_id,
                turns_run=turns_run,
                tool_calls_executed=tool_calls_executed,
                tot_cost=tot_cost,
                task_budget_usd=task_budget_val,
                tool_history=tool_history,
            )
            # Never overwrite a rich prior checkpoint summary with boilerplate when post-resume wrap-up fails
            if ckpt is not None and str(ckpt.get("summary") or "").strip():
                final_text = (
                    f"{final_text}\n\n### Preserved Prior Checkpoint Summary\n"
                    f"{str(ckpt['summary']).strip()}"
                )
        elif task_id not in final_text:
            final_text = f"{final_text}\n\n[Checkpoint saved — resume with `resume {task_id}` (`resume_task_id=\"{task_id}\"`)]"

        checkpoint_path = _persist_task_checkpoint(stop_reason_val=stop_reason, summary_text=final_text)

    tier_for_footer = _compute_tier_for_footer()
    post_dec = led.decide_tier()
    footer = format_telemetry_footer(
        profile_label=footer_profile_label,
        tier_used=tier_for_footer,
        turns=turns_run,
        think_tok=tot_think,
        out_tok=tot_out,
        uncached_in=tot_uncached_in,
        cached_in=tot_cached_in,
        task_cost_usd=tot_cost,
        post_decision=post_dec,
        stopped_by_limit=stopped_by_limit,
        conversation_id=conversation_id,
    )
    _emit_progress("finished", stop_reason=stop_reason)

    out_payload: dict[str, Any] = {
        "status": "ok" if stop_reason == "completed" else stop_reason,
        "stop_reason": stop_reason,
        "fallback_to_ultra": stopped_by_limit,
        "task_id": task_id,
        "mode": active_mode,
        "model": profile_label,
        "model_id": model_id,
        "thinking_level": thinking_level,
        "requested_service_tier": requested_tier,
        "last_service_tier": last_tier,
        "flex_upgraded_to_standard": flex_upgraded_to_standard,
        "flex_upgrade_reason": flex_upgrade_reason,
        "turns": turns_run,
        "tool_calls": tool_calls_executed,
        "cua_ultra_delegations": cua_delegations,
        "tokens": {
            "uncached_input": tot_uncached_in,
            "cached_input": tot_cached_in,
            "thinking": tot_think,
            "visible_output": tot_out,
        },
        "task_cost_usd": round(tot_cost, 4),
        "task_budget_usd": round(task_budget_val, 2),
        "max_wall_sec": round(_effective_wall_sec(last_tier), 1),
        "daily_spend_usd": round(post_dec.spent_today_usd, 4),
        "daily_limit_usd": round(post_dec.effective_limit_usd, 2),
        "daily_pct_used": round(post_dec.pct_used * 100.0, 1),
        "answer": final_text,
        "footer": footer,
    }
    if flex_upgraded_to_standard:
        out_payload["service_tier_transition"] = "Flex->Std"
    if checkpoint_path is not None:
        out_payload["resume_task_id"] = task_id
        out_payload["checkpoint_path"] = str(checkpoint_path)
    if resumed_from_id:
        out_payload["resumed_from_task_id"] = resumed_from_id
        out_payload["prior_turns_run"] = prior_turns_run
        out_payload["prior_task_cost_usd"] = round(prior_task_cost_usd, 4)
        out_payload["cumulative_task_cost_usd"] = round(prior_task_cost_usd + tot_cost, 4)
    if stopped_by_limit:
        out_payload["message"] = (
            "Daily API spend cap reached mid-task; inspect workspace state, complete any remaining steps "
            "using Ultra end-to-end (or bump today's limit and resume with resume_task_id), and echo the footer line verbatim."
        )
    return out_payload
