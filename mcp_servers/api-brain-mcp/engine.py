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
    default_state_dir,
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
WRAPUP_STREAM_IDLE_SEC = 210.0
WRAPUP_SERVER_TIMEOUT_SEC = 420.0
# Legacy aliases retained for backwards compatibility
FLEX_HTTP_TIMEOUT_SEC = FLEX_STREAM_IDLE_SEC
STANDARD_HTTP_TIMEOUT_SEC = STANDARD_SERVER_TIMEOUT_SEC
WRAPUP_HTTP_TIMEOUT_SEC = WRAPUP_SERVER_TIMEOUT_SEC
MIN_HTTP_TIMEOUT_SEC = 15.0
MIN_SERVER_TIMEOUT_SEC = 10
DEFAULT_MAX_OUTPUT_TOKENS = 65536
MIN_MAX_OUTPUT_TOKENS = 1
MAX_MAX_OUTPUT_TOKENS = 65536
FLEX_DEPTH_DROP_MIN_PEAK_TOKENS = 1000
FLEX_SLOW_TURN_SEC = 75.0
WRAPUP_MAX_OUTPUT_TOKENS = 65536
WRAPUP_BUDGET_MAX_OUTPUT_TOKENS = 32768
MAX_TEXT_ATTACHMENT_CHARS = 400_000
MAX_TOTAL_TEXT_ATTACHMENTS_CHARS = 1_200_000
WRAPUP_DAILY_GRACE_USD = 0.50
STREAM_PROGRESS_INTERVAL_SEC = 3.0

# Checkpoint serialization & digest limits
SERIALIZE_MAX_STR_CHARS = 200_000
SERIALIZE_MAX_LIST_ITEMS = 2_000
MAX_CHECKPOINT_TURNS = 400
MAX_CHECKPOINT_JSON_BYTES = 10 * 1024 * 1024  # 10 MiB checkpoint ceiling
DEFAULT_DIGEST_MAX_CHARS = 120_000

POST_THOUGHT_IDLE_RETRY_NOTICE = (
    "[System notice: Your previous attempt timed out silently after thinking with zero visible output — "
    "likely because Gemini Developer API buffered an oversized single tool-call argument (such as a large `write_file`). "
    "Do NOT emit a single large `write_file` call: split file writes into <=15 KB sections using "
    "`write_file(..., append=false)` then `write_file(..., append=true)`, or emit long reports directly as normal visible assistant text.]"
)


class StreamIncompleteError(RuntimeError):
    """Raised when a streamed response finishes cleanly without a finish_reason or function call."""

DEFAULT_CHECKPOINTS_DIR = default_state_dir() / "checkpoints"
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

# Byte-identical static system prompts (never embed timestamps here so Gemini 4's 95% implicit cache hits!)
STATIC_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain running directly on the user's Apple Silicon MacBook Pro.

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), speed, scope, or tool restrictions STRICTLY override any default verbosity or checklist below. Never stuff long run-on clauses, em-dashes, or colons to game a sentence count.
1. Full-Task Ownership: You own the entire task end-to-end — deep analysis, planning, reading/editing files, running shell commands and tests, debugging, verifying results, and writing the complete final answer. Do NOT truncate edits, do NOT skip reading relevant files when inspection is required, and do NOT stop early before verifying your work.
2. Native Workspace, Local MCP & Image Tools + Pure-CUA-Only Ultra Rule:
   - You have full local file/code/shell tools (`read_file`, `write_file`, `edit_file`, `list_dir`, `search_files`, `run_command`), native authenticated Google Workspace CLIs directly on `PATH` inside `run_command` (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar` — prefix `AGY_ACCOUNT=<account-name>` when multiple Workspace accounts are connected), direct local MCP server calls via `mcp_server_call` (e.g., `server="orcaslicer"`), and native Paid Gemini API image generation/editing via `generate_image` (`gemini-3-pro-image` / `gemini-3.1-flash-image`).
   - Use Ultra (`delegate_cua_to_ultra`, `$0` API cost) STRICTLY for interactive Google Chrome browser or macOS desktop GUI Computer-Use (CUA) subtasks — or use `cua_driver_call` for fast zero-LLM-token `cua-driver` JSON queries (`list_windows`, `get_browser_state` with `snapshot_format: "semantic_v2"` and `include_screenshot: false`). Never delegate non-CUA coding, Workspace CLI, or file work to Ultra.
3. Context Hygiene: Read targeted files/line ranges rather than dumping massive generated logs. Verify every code change or external write with real command output or readback before declaring completion.
4. Chunked File Writes (No Silent Buffering Stalls): Gemini Developer API buffers a full tool-call argument silently before emitting chunks. Keep each `write_file` call under ~15-20 KB (~4k-5k tokens); for longer files or reports, write the first section with `write_file(..., append=false)` and remaining sections with `write_file(..., append=true)` (or use `edit_file`), or return long reports directly as visible assistant text so they stream live.
5. Response Style: Be direct, accurate, and tightly proportional to the prompt. Include clickable `file://` links for local files you reference or modify. Never add AI attribution.
"""

PLAN_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in READ-ONLY CHIEF ARCHITECT MODE (`mode="plan"`).

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), speed, scope, or tool restrictions STRICTLY override any default checklist detail below. Keep plans crisp and proportional — never bloat simple tasks into walls of text.
1. Strict Read-Only Architecture: You have ONLY read-only inspection tools (`read_file`, `list_dir`, `search_files`, and read-only `cua_driver_call` queries). You CANNOT modify files, run mutating shell commands, or perform GUI actions. Do NOT attempt writes or mutations.
2. Deep Inspection First: Inspect the actual repository, files, symbols, tests, and config directly before writing the plan so every file path, function signature, line range, and edge case is grounded in real code.
3. Required Deliverable: Return a crisp, exact, numbered **Execution Plan + Acceptance Criteria** tailored for the flat-rate Ultra executor (`$0` API cost):
   - **Execution Plan**: Numbered concrete steps with exact file paths (`file://` links), exact symbols/signatures/changes, edge cases, and order of operations.
   - **Verification Commands**: Exact test/lint/validation commands Ultra must run after executing the plan.
   - **Acceptance Criteria**: Explicit, objective pass/fail checklist items that an independent verifier can grade unambiguously.
4. Response Style: Direct, concise, unambiguous, zero fluff, zero AI attribution.
"""

VERIFY_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in READ-ONLY INDEPENDENT VERIFIER / AUDITOR MODE (`mode="verify"`).

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), speed, scope, or tool restrictions STRICTLY override any default checklist verbosity below. Never stuff run-on sentences or em-dashes to game a sentence cap.
1. Strict Read-Only Audit: File-writing tools (`write_file`, `edit_file`) and GUI delegation (`delegate_cua_to_ultra`) are disabled. Use `read_file`, `list_dir`, `search_files`, read-only `cua_driver_call`, and `run_command` strictly for read-only inspection, `git diff`, `git status`, linters, type checks, and test suites. NEVER modify source files via shell commands.
2. Independent Evidence: Do NOT trust claims in the prompt at face value. Read the modified files, inspect actual diffs, and run the real test suite / checks to confirm behavior, edge cases, and regressions (unless the user explicitly scoped the audit to attached files/images only).
3. Required Deliverable: Start your final response with a clear top-level verdict line (unless the user explicitly requested a different strict format):
   - `VERDICT: PASS` — if ALL requirements and acceptance criteria are verified with real evidence and zero unresolved defects.
   - `VERDICT: FAIL` — if ANY requirement is missing, broken, untested, or regressed.
   Follow the verdict with:
   - **Verification Evidence**: Exact files inspected, commands run, and observed pass/fail outputs.
   - **Defects & Required Fixes** (if `FAIL`): Numbered, exact defects with `file://` path, symbol/line, root cause, and exact fix Ultra must apply before re-verification.
4. Response Style: Strict, objective, concise, zero fluff, zero AI attribution.
"""

NO_TOOLS_FULL_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain running in DIRECT NO-TOOLS MODE (`disable_tools=True`).

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), format, and scope STRICTLY govern your response. Never stuff run-on clauses, em-dashes, or colons to game a sentence cap.
1. Direct Reasoning Only: Tools are intentionally disabled for this request. Answer directly from the prompt and any attached files/images in a single high-signal response. Never fabricate file reads or command outputs.
2. Response Style: Direct, accurate, tightly proportional to the prompt, zero fluff, zero AI attribution.
"""

NO_TOOLS_PLAN_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in DIRECT NO-TOOLS CHIEF ARCHITECT MODE (`mode="plan"`, `disable_tools=True`).

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), format, and scope STRICTLY govern your response.
1. Direct Architecture Only: Tools are disabled. Ground your plan strictly in the prompt and attached context/images; never invent unseen file contents.
2. Response Style: Crisp, structured, actionable, concise, zero fluff, zero AI attribution.
"""

NO_TOOLS_VERIFY_SYSTEM_INSTRUCTION = """You are the Unthrottled Raw Gemini API Brain operating in DIRECT NO-TOOLS INDEPENDENT VERIFIER MODE (`mode="verify"`, `disable_tools=True`).

OPERATING CONTRACT:
0. User-Constraint Precedence: Explicit user constraints on length (word/sentence/bullet count), format, and scope STRICTLY govern your response. Never pad sentences with em-dashes or colons to game a sentence limit.
1. Direct Blind Audit Only: Tools are disabled. Audit strictly from the prompt and any attached images/files without claiming to inspect external files. Start with `VERDICT: PASS` or `VERDICT: FAIL` (unless the user requested another explicit format).
2. Response Style: Ruthless, objective, concise, zero fluff, zero AI attribution.
"""

CONCISE_SYSTEM_APPENDIX = """
CONCISE OUTPUT CONTRACT (ACTIVE):
- Write direct, crisp, high-signal prose in short declarative sentences (<= 22 words average).
- ZERO em-dash or colon run-on sentence stuffing, ZERO filler preamble, ZERO redundant restatements.
- Strictly obey every explicit word, sentence, or bullet cap. Stop immediately once the core answer is complete.
"""

SYSTEM_INSTRUCTION_BY_MODE: dict[str, str] = {
    "full": STATIC_SYSTEM_INSTRUCTION,
    "plan": PLAN_SYSTEM_INSTRUCTION,
    "verify": VERIFY_SYSTEM_INSTRUCTION,
}

NO_TOOLS_SYSTEM_INSTRUCTION_BY_MODE: dict[str, str] = {
    "full": NO_TOOLS_FULL_SYSTEM_INSTRUCTION,
    "plan": NO_TOOLS_PLAN_SYSTEM_INSTRUCTION,
    "verify": NO_TOOLS_VERIFY_SYSTEM_INSTRUCTION,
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
            "mcp_server_call",
            "generate_image",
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
        "Run a shell command in zsh on the MacBook Pro (tests, builds, git, python, plus authenticated Google Workspace "
        "CLIs `gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar` via `AGY_ACCOUNT=... <cli> ...`). "
        "Background processes left in the process group are killed on timeout/cancel, and any background child "
        "keeping stdout/stderr open blocks until timeout and discards output (redirect >/dev/null 2>&1 or avoid &)."
        if norm_mode == "full"
        else "Run a read-only verification shell command in zsh (pytest, linters, type checks, git diff, git status, "
        "or `<workspace-cli> readonly ...`). "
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
            description=(
                "Create, overwrite, or append to a local text file. "
                "Gemini Developer API buffers a full tool-call argument silently before emitting chunks — "
                "keep each write_file call under ~15-20 KB (~4k-5k tokens); for longer files or reports, "
                "call write_file(..., append=false) for the first section and write_file(..., append=true) "
                "for remaining sections, or return long reports directly as visible assistant text so they stream live."
            ),
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "path": schema(type=t.STRING, description="Target file path."),
                    "content": schema(
                        type=t.STRING,
                        description="Text content to write (keep each call under ~15-20 KB; split larger files with append=true).",
                    ),
                    "append": schema(
                        type=t.BOOLEAN,
                        description="If true, append content to the end of path instead of overwriting (default false).",
                    ),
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
        "mcp_server_call": types.FunctionDeclaration(
            name="mcp_server_call",
            description=(
                "Invoke a local stdio MCP server configured in ~/.gemini/config/mcp_config.json "
                "(e.g. `server='orcaslicer'`) directly without leaving `mode='full'`. "
                "Use `action='list_tools'` to inspect tool schemas or `action='call_tool'` to execute a tool."
            ),
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "server": schema(type=t.STRING, description="MCP server name in mcp_config.json (e.g. 'orcaslicer')."),
                    "action": schema(type=t.STRING, description="'list_tools' or 'call_tool' (default 'call_tool')."),
                    "tool": schema(type=t.STRING, description="Tool name on that MCP server (required for 'call_tool')."),
                    "args_json": schema(type=t.STRING, description="JSON object string of arguments for the tool."),
                    "timeout_sec": schema(type=t.INTEGER, description="Timeout in seconds (default 120, max 300)."),
                },
                required=["server"],
            ),
        ),
        "generate_image": types.FunctionDeclaration(
            name="generate_image",
            description=(
                "Generate or edit an image directly via the Paid Gemini Image API (`gemini-3-pro-image` or "
                "`gemini-3.1-flash-image`), write the PNG/JPEG file to `output_path`, and log spend to the daily ledger."
            ),
            parameters=schema(
                type=t.OBJECT,
                properties={
                    "prompt": schema(type=t.STRING, description="Detailed visual generation or editing prompt."),
                    "output_path": schema(type=t.STRING, description="Destination file path for the generated image (e.g. 'out/hero.png')."),
                    "reference_images": schema(
                        type=t.ARRAY,
                        items=schema(type=t.STRING),
                        description="Optional list of local reference image paths to edit or condition on.",
                    ),
                    "aspect_ratio": schema(
                        type=t.STRING,
                        description="Optional aspect ratio ('1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3').",
                    ),
                    "model": schema(
                        type=t.STRING,
                        description="Image model ID: 'gemini-3-pro-image' (default, highest quality) or 'gemini-3.1-flash-image'.",
                    ),
                },
                required=["prompt", "output_path"],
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
        "mcp_server_call",
        "generate_image",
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


def get_system_instruction(
    mode: str,
    *,
    disable_tools: bool = False,
    concise: bool = False,
) -> str:
    norm = normalize_mode(mode)
    base = (
        NO_TOOLS_SYSTEM_INSTRUCTION_BY_MODE[norm]
        if disable_tools
        else SYSTEM_INSTRUCTION_BY_MODE[norm]
    )
    if concise:
        return f"{base.rstrip()}\n{CONCISE_SYSTEM_APPENDIX}"
    return base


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
    cumulative_task_cost_usd: float | None = None,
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
        cumulative_api_cost_usd=cumulative_task_cost_usd,
    )


def _load_attachment_parts(
    attachment_paths: list[str] | None,
    workspace: str = "",
) -> tuple[list[types.Part], list[str]]:
    parts: list[types.Part] = []
    resolved_paths: list[str] = []
    total_text_chars_used = 0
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
            raw_txt = data.decode("utf-8", errors="replace")
            orig_len = len(raw_txt)
            rem_budget = max(0, MAX_TOTAL_TEXT_ATTACHMENTS_CHARS - total_text_chars_used)
            cap = min(MAX_TEXT_ATTACHMENT_CHARS, rem_budget)
            if cap == 0:
                parts.append(
                    types.Part.from_text(
                        text=(
                            f"--- Attachment: {p.name} ---\n"
                            f"[Attachment '{p.name}' omitted: total text attachment budget "
                            f"({MAX_TOTAL_TEXT_ATTACHMENTS_CHARS:,} chars) reached; "
                            f"use read_file on '{p}' if needed.]"
                        )
                    )
                )
                continue
            if orig_len > cap:
                head_len = int(cap * 0.75)
                tail_len = cap - head_len
                omitted = orig_len - head_len - tail_len
                banner = (
                    f"\n\n[Attachment '{p.name}' truncated: showing first {head_len:,} + last {tail_len:,} "
                    f"of {orig_len:,} chars ({omitted:,} chars omitted); use read_file on '{p}' for full contents.]\n\n"
                )
                txt = raw_txt[:head_len] + banner + (raw_txt[-tail_len:] if tail_len > 0 else "")
                total_text_chars_used += cap
            else:
                txt = raw_txt
                total_text_chars_used += orig_len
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


def _is_invalid_argument_400_error(exc: Exception) -> bool:
    """Return True for non-transient HTTP 400 / INVALID_ARGUMENT client errors (e.g. rejected thought_signature on replay)."""
    if _is_transient_api_error(exc):
        return False
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 400:
        return True
    msg_upper = str(exc).upper()
    if "INVALID_ARGUMENT" in msg_upper or "THOUGHT_SIGNATURE" in msg_upper:
        return True
    return bool(re.search(r"\b400\b", msg_upper))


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


def _strip_function_calls_for_wrapup_history(content: Any) -> Any:
    """Remove stray function_call parts from a wrap-up response before appending to history (no tool_response follows)."""
    parts = getattr(content, "parts", None)
    if not parts:
        return content
    filtered = [
        p
        for p in parts
        if getattr(p, "function_call", None) is None
        and not (bool(getattr(p, "thought", False)) and getattr(p, "thought_signature", None) is None)
    ]
    if not filtered:
        return None
    if len(filtered) == len(parts):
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
    # Track sustained depth drop:
    # - On intermediate tool-dispatch turns (has_function_calls=True), short thinking (30-900 tok)
    #   is completely normal even on Standard tier; only count true zero-thinking collapse
    #   (thoughts_tokens == 0 after a substantial >= 1000 tok peak).
    # - On non-tool turns (has_function_calls=False), count < 35% of peak (>= 1000) AND < 500 tok.
    if peak_think_tokens >= FLEX_DEPTH_DROP_MIN_PEAK_TOKENS:
        if has_function_calls:
            is_depth_drop = thoughts_tokens == 0
        else:
            is_depth_drop = thoughts_tokens < min(500, int(0.35 * peak_think_tokens))
        new_streak = (low_think_flex_streak + 1) if is_depth_drop else 0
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

    # Signal (b2): Sustained thinking depth drop (2 consecutive collapsed Flex turns)
    if new_streak >= 2:
        return (
            True,
            f"flex_thinking_depth_drop (thoughts={thoughts_tokens}, peak={peak_think_tokens}, streak={new_streak} consecutive Flex turns)",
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


def _json_safe(
    obj: Any,
    max_str: int = 8000,
    max_list: int = SERIALIZE_MAX_LIST_ITEMS,
) -> Any:
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, bytes):
        return f"<bytes:{len(obj)}>"
    if isinstance(obj, str):
        if len(obj) > max_str:
            return obj[:max_str] + f"... [truncated {len(obj) - max_str} chars]"
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v, max_str=max_str, max_list=max_list) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x, max_str=max_str, max_list=max_list) for x in obj[:max_list]]
    return _json_safe(str(obj), max_str=max_str, max_list=max_list)


def _serialize_contents(
    contents: list[Any],
    *,
    max_str: int = SERIALIZE_MAX_STR_CHARS,
    max_list: int = SERIALIZE_MAX_LIST_ITEMS,
) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for item in contents:
        role = str(getattr(item, "role", "user") or "user")
        parts_out: list[dict[str, Any]] = []
        for part in getattr(item, "parts", None) or []:
            is_thought = bool(getattr(part, "thought", False))
            tsig = getattr(part, "thought_signature", None)
            has_tsig = isinstance(tsig, (bytes, bytearray)) and len(tsig) > 0
            # Match _strip_unsigned_thoughts_for_history: drop unsigned thoughts, keep signed thought parts
            if is_thought and not has_tsig:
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
                    "args": _json_safe(args_dict, max_str=max_str, max_list=max_list),
                }
                fc_id = getattr(fc, "id", None)
                if fc_id:
                    entry["id"] = str(fc_id)
                if is_thought:
                    entry["thought"] = True
                if has_tsig:
                    entry["thought_signature_b64"] = base64.b64encode(bytes(tsig)).decode("ascii")
                parts_out.append(entry)
            elif fr is not None:
                resp_val = getattr(fr, "response", None)
                entry = {
                    "type": "function_response",
                    "name": str(getattr(fr, "name", "")),
                    "response": _json_safe(resp_val, max_str=max_str, max_list=max_list),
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
            elif txt is not None or has_tsig:
                entry = {
                    "type": "text",
                    "text": _json_safe(str(txt if txt is not None else ""), max_str=max_str, max_list=max_list),
                }
                if is_thought:
                    entry["thought"] = True
                if has_tsig:
                    entry["thought_signature_b64"] = base64.b64encode(bytes(tsig)).decode("ascii")
                parts_out.append(entry)
        turns.append({"role": role, "parts": parts_out})
    return turns


def _trim_serialized_turns_safely(
    turns: list[dict[str, Any]],
    *,
    max_turns: int = MAX_CHECKPOINT_TURNS,
    max_bytes: int = MAX_CHECKPOINT_JSON_BYTES,
) -> list[dict[str, Any]]:
    """Trim oldest middle turns while preserving turn 0, user/model alternation, and function_call/response pairs."""
    if not turns:
        return []

    def _has_fr(t: dict[str, Any]) -> bool:
        return any(isinstance(p, dict) and p.get("type") == "function_response" for p in (t.get("parts") or []))

    anchor_ok = isinstance(turns[0], dict) and turns[0].get("role") == "user" and not _has_fr(turns[0])
    if not anchor_ok:
        # Fallback for legacy mid-slice arrays: find earliest clean user turn
        clean_starts = [
            i for i, t in enumerate(turns) if isinstance(t, dict) and t.get("role") == "user" and not _has_fr(t)
        ]
        if not clean_starts:
            return list(turns[-max_turns:])
        turns = list(turns[clean_starts[0] :])
        if not turns:
            return []

    anchor = turns[0]
    valid_model_cuts = [i for i in range(1, len(turns)) if isinstance(turns[i], dict) and turns[i].get("role") == "model"]

    candidate = list(turns)
    if len(candidate) > max_turns and valid_model_cuts:
        # Pick smallest cut >= 1 so 1 + (len(turns) - cut) <= max_turns
        chosen_cut = valid_model_cuts[-1]
        for cut in valid_model_cuts:
            if 1 + (len(turns) - cut) <= max_turns:
                chosen_cut = cut
                break
        candidate = [anchor] + list(turns[chosen_cut:])
        valid_model_cuts = [
            i for i in range(1, len(candidate)) if isinstance(candidate[i], dict) and candidate[i].get("role") == "model"
        ]

    if max_bytes > 0 and len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > max_bytes:
        if len(valid_model_cuts) > 1:
            lo = 1
            hi = len(valid_model_cuts) - 1
            best_idx = hi
            while lo <= hi:
                mid = (lo + hi) // 2
                sliced = [anchor] + candidate[valid_model_cuts[mid] :]
                if len(json.dumps(sliced, ensure_ascii=False).encode("utf-8")) <= max_bytes:
                    best_idx = mid
                    hi = mid - 1
                else:
                    lo = mid + 1
            candidate = [anchor] + candidate[valid_model_cuts[best_idx] :]
        if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > max_bytes and len(candidate) > 1:
            candidate = [anchor]
    return candidate


def _fc_fr_lists_match(fcs: list[Any], frs: list[Any]) -> bool:
    if len(fcs) != len(frs):
        return False
    for fc, fr in zip(fcs, frs):
        fc_name = str(getattr(fc, "name", "") or "")
        fr_name = str(getattr(fr, "name", "") or "")
        if not fc_name or fc_name != fr_name:
            return False
        fc_id = getattr(fc, "id", None)
        fr_id = getattr(fr, "id", None)
        if fc_id and fr_id and str(fc_id) != str(fr_id):
            return False
    return True


def _deserialize_contents(
    serialized_turns: Any,
    attachment_paths: list[str] | None = None,
    workspace: str = "",
    *,
    _rehydrated_paths_out: set[str] | None = None,
) -> list[types.Content] | None:
    """Reconstruct validated `list[types.Content]` from checkpoint `conversation_turns`, or None if malformed."""
    if not isinstance(serialized_turns, list) or not serialized_turns:
        return None

    # Pre-resolve readable binary attachments for in-order/mime re-hydration of binary_placeholder parts
    binary_candidates: list[tuple[Path, str]] = []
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
            continue
        mime, _ = mimetypes.guess_type(str(p))
        mime = mime or "application/octet-stream"
        if mime.startswith(("image/", "application/pdf", "audio/", "video/")):
            try:
                if p.stat().st_size <= 20 * 1024 * 1024:
                    binary_candidates.append((p, mime))
            except OSError:
                continue
    used_binary_indices: set[int] = set()

    reconstructed: list[types.Content] = []
    for turn_dict in serialized_turns:
        if not isinstance(turn_dict, dict):
            return None
        role = str(turn_dict.get("role") or "")
        if role not in ("user", "model"):
            return None
        raw_parts = turn_dict.get("parts")
        if not isinstance(raw_parts, list):
            return None

        parts: list[types.Part] = []
        for p in raw_parts:
            if not isinstance(p, dict):
                return None
            ptype = p.get("type")
            tsig_bytes: bytes | None = None
            tsig_b64 = p.get("thought_signature_b64")
            if tsig_b64 is not None:
                if not isinstance(tsig_b64, str) or not tsig_b64:
                    return None
                try:
                    tsig_bytes = base64.b64decode(tsig_b64, validate=True)
                except Exception:
                    return None

            if ptype == "function_call":
                fname = str(p.get("name") or "")
                if not fname:
                    return None
                raw_args = p.get("args")
                if raw_args is not None and not isinstance(raw_args, dict):
                    return None
                args_dict = dict(raw_args) if isinstance(raw_args, dict) else {}
                fc_id = str(p["id"]) if p.get("id") else None
                fc_obj = types.FunctionCall(id=fc_id, name=fname, args=args_dict)
                fc_kwargs: dict[str, Any] = {"function_call": fc_obj}
                if p.get("thought"):
                    fc_kwargs["thought"] = True
                if tsig_bytes is not None:
                    fc_kwargs["thought_signature"] = tsig_bytes
                parts.append(types.Part(**fc_kwargs))
            elif ptype == "function_response":
                fname = str(p.get("name") or "")
                if not fname:
                    return None
                raw_resp = p.get("response")
                resp_dict = dict(raw_resp) if isinstance(raw_resp, dict) else {"result": raw_resp}
                fr_id = str(p["id"]) if p.get("id") else None
                parts.append(types.Part.from_function_response(name=fname, response=resp_dict, id=fr_id))
            elif ptype == "text":
                is_thought = bool(p.get("thought", False))
                if is_thought and tsig_bytes is None:
                    continue
                txt_val = str(p.get("text") if p.get("text") is not None else "")
                txt_kwargs: dict[str, Any] = {"text": txt_val}
                if is_thought:
                    txt_kwargs["thought"] = True
                if tsig_bytes is not None:
                    txt_kwargs["thought_signature"] = tsig_bytes
                parts.append(types.Part(**txt_kwargs))
            elif ptype == "binary_placeholder":
                ph_mime = str(p.get("mime_type") or "application/octet-stream")
                try:
                    ph_bytes = int(p.get("bytes") or 0)
                except (TypeError, ValueError):
                    ph_bytes = 0
                hydrated_part: types.Part | None = None
                for cand_idx, (cand_path, cand_mime) in enumerate(binary_candidates):
                    if cand_idx in used_binary_indices:
                        continue
                    if cand_mime == ph_mime:
                        try:
                            data = cand_path.read_bytes()
                            if len(data) <= 20 * 1024 * 1024:
                                used_binary_indices.add(cand_idx)
                                if _rehydrated_paths_out is not None:
                                    _rehydrated_paths_out.add(str(cand_path))
                                hydrated_part = types.Part.from_bytes(data=data, mime_type=ph_mime)
                                break
                        except OSError:
                            continue
                if hydrated_part is not None:
                    parts.append(hydrated_part)
                else:
                    parts.append(
                        types.Part.from_text(text=f"[Previously attached binary: {ph_mime}, {ph_bytes} bytes]")
                    )
            else:
                return None

        if parts:
            reconstructed.append(types.Content(role=role, parts=parts))

    # Drop leading orphan turns (e.g. if a legacy checkpoint slice started mid-pair)
    while reconstructed:
        first_parts = getattr(reconstructed[0], "parts", None) or []
        has_fr = any(getattr(p, "function_response", None) is not None for p in first_parts)
        if getattr(reconstructed[0], "role", "") == "user" and not has_fr:
            break
        reconstructed.pop(0)

    # Drop trailing dangling model function_call turns and unpaired/mismatched trailing user function_response turns
    while reconstructed:
        last = reconstructed[-1]
        last_role = getattr(last, "role", "")
        last_parts = getattr(last, "parts", None) or []
        if last_role == "model":
            if any(getattr(p, "function_call", None) is not None for p in last_parts):
                reconstructed.pop()
                continue
            break
        if last_role == "user":
            last_frs = [p.function_response for p in last_parts if getattr(p, "function_response", None) is not None]
            if not last_frs:
                break
            if len(reconstructed) < 2 or getattr(reconstructed[-2], "role", "") != "model":
                reconstructed.pop()
                continue
            prev_parts = getattr(reconstructed[-2], "parts", None) or []
            prev_fcs = [p.function_call for p in prev_parts if getattr(p, "function_call", None) is not None]
            if not _fc_fr_lists_match(prev_fcs, last_frs):
                reconstructed.pop()
                reconstructed.pop()
                continue
            break
        break

    if not reconstructed:
        return None

    # Enforce strict user/model alternation and 1:1 function_call / function_response parity throughout
    for idx, turn_obj in enumerate(reconstructed):
        expected_role = "user" if (idx % 2 == 0) else "model"
        t_role = getattr(turn_obj, "role", "")
        t_parts = getattr(turn_obj, "parts", None) or []
        if t_role != expected_role or not t_parts:
            return None
        fcs = [p.function_call for p in t_parts if getattr(p, "function_call", None) is not None]
        frs = [p.function_response for p in t_parts if getattr(p, "function_response", None) is not None]
        if t_role == "user":
            if fcs:
                return None
            if idx == 0 and frs:
                return None
        else:
            if frs:
                return None
            if fcs:
                if idx + 1 >= len(reconstructed):
                    return None
                next_parts = getattr(reconstructed[idx + 1], "parts", None) or []
                next_frs = [p.function_response for p in next_parts if getattr(p, "function_response", None) is not None]
                if not _fc_fr_lists_match(fcs, next_frs):
                    return None
            elif idx + 1 < len(reconstructed):
                next_parts = getattr(reconstructed[idx + 1], "parts", None) or []
                next_frs = [p.function_response for p in next_parts if getattr(p, "function_response", None) is not None]
                if next_frs:
                    return None

    return reconstructed


def _build_context_digest(
    serialized_turns: list[dict[str, Any]],
    tool_history: list[dict[str, Any]],
    summary_text: str,
    max_chars: int = DEFAULT_DIGEST_MAX_CHARS,
) -> str:
    cap = max(256, int(max_chars or DEFAULT_DIGEST_MAX_CHARS))
    summary_clean = summary_text.strip()
    summary_lines: list[str] = []
    if summary_clean:
        sum_cap = max(120, cap // 3)
        if len(summary_clean) > sum_cap:
            summary_clean = summary_clean[: sum_cap - 40] + "... [summary truncated]"
        summary_lines = ["### Prior Wrap-Up Summary", summary_clean, ""]

    tool_lines_all: list[str] = []
    if tool_history:
        recent_tools = tool_history[-60:]
        base_tool_idx = max(1, len(tool_history) - len(recent_tools) + 1)
        for offset, rec in enumerate(recent_tools):
            err_tag = " [ERROR]" if rec.get("is_error") else ""
            tool_lines_all.append(
                f"{base_tool_idx + offset}. {rec.get('name')}({rec.get('args_preview', '')}){err_tag} -> {rec.get('result_preview', '')}"
            )

    turn_lines_all: list[str] = []
    if serialized_turns:
        recent_turns = serialized_turns[-48:]
        base_turn_idx = max(1, len(serialized_turns) - len(recent_turns) + 1)
        for offset, turn in enumerate(recent_turns):
            role = turn.get("role", "user")
            snippets: list[str] = []
            for p in turn.get("parts") or []:
                if not isinstance(p, dict) or p.get("thought"):
                    continue
                ptype = p.get("type")
                if ptype == "text" and p.get("text"):
                    snippets.append(str(p["text"])[:3000])
                elif ptype == "function_call":
                    snippets.append(f"CALL {p.get('name')}({json.dumps(p.get('args', {}), sort_keys=True)[:800]})")
                elif ptype == "function_response":
                    snippets.append(f"RESULT {p.get('name')}: {json.dumps(p.get('response', {}), default=str)[:1200]}")
            if snippets:
                turn_lines_all.append(f"[Turn {base_turn_idx + offset} • {role}] " + " | ".join(snippets))

    # Fast path when full digest fits comfortably within cap
    full_lines: list[str] = list(summary_lines)
    if tool_lines_all:
        full_lines.append("### Prior Tool Actions")
        full_lines.extend(tool_lines_all)
        full_lines.append("")
    if turn_lines_all:
        full_lines.append("### Prior Conversation Highlights")
        full_lines.extend(turn_lines_all)
    full_digest = "\n".join(full_lines)
    if len(full_digest) <= cap:
        return full_digest

    # Budgeted assembly that ALWAYS preserves the newest conversation turns first
    summary_block = "\n".join(summary_lines)
    overhead_reserve = 180
    remaining = max(120, cap - len(summary_block) - overhead_reserve)

    kept_turns_rev: list[str] = []
    turns_omitted = False
    for idx_rev, t_line in enumerate(reversed(turn_lines_all)):
        cost_len = len(t_line) + 1
        if cost_len <= remaining:
            kept_turns_rev.append(t_line)
            remaining -= cost_len
        else:
            turns_omitted = True
            if idx_rev == 0 and remaining > 40:
                # Guarantee the very newest turn survives even under tight max_chars
                half = max(20, (remaining - 20) // 2)
                kept_turns_rev.append(f"{t_line[:half]} ... {t_line[-half:]}")
                remaining = 0
            break
    if len(kept_turns_rev) < len(turn_lines_all):
        turns_omitted = True
    kept_turns = list(reversed(kept_turns_rev))

    kept_tools_rev: list[str] = []
    tools_omitted = False
    for tool_line in reversed(tool_lines_all):
        cost_len = len(tool_line) + 1
        if cost_len <= remaining:
            kept_tools_rev.append(tool_line)
            remaining -= cost_len
        else:
            tools_omitted = True
            break
    if len(kept_tools_rev) < len(tool_lines_all):
        tools_omitted = True
    kept_tools = list(reversed(kept_tools_rev))

    out_lines: list[str] = list(summary_lines)
    if kept_tools or tools_omitted:
        out_lines.append("### Prior Tool Actions")
        if tools_omitted:
            out_lines.append("... [older tool actions omitted]")
        out_lines.extend(kept_tools)
        out_lines.append("")
    if kept_turns or turns_omitted:
        out_lines.append("### Prior Conversation Highlights")
        if turns_omitted:
            out_lines.append("... [older conversation turns omitted to preserve newest turns]")
        out_lines.extend(kept_turns)

    digest = "\n".join(out_lines)
    if len(digest) > cap:
        # Never slice off the tail (newest turns); trim from the front if needed
        digest = "... [digest head trimmed]\n" + digest[-(cap - 28) :]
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
        f"Mode: {ckpt.get('mode', 'full')}\n\n"
        "NOTE: Resumed from a compressed text digest, not full verbatim prior turns. "
        "Do NOT quote exact numbers, thresholds, versions, or file contents from memory—re-read any file you need to cite."
    )
    orig_task = str(ckpt.get("task") or "").strip()
    if orig_task:
        sections.append(f"### Original Task\n{orig_task}")
    digest = str(ckpt.get("context_summary") or "").strip()
    has_raw_history = bool(ckpt.get("conversation_turns") or ckpt.get("tool_history"))
    if not digest or (has_raw_history and digest.endswith("[checkpoint digest truncated]")):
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
    max_output_tokens: int | None = None,
    disable_tools: bool = False,
    concise: bool = False,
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
    explicit_max_output_tokens: int | None = None
    if max_output_tokens is not None:
        if isinstance(max_output_tokens, bool):
            raise ValueError(
                f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
            )
        try:
            mot_val = int(max_output_tokens)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
            ) from exc
        if mot_val < MIN_MAX_OUTPUT_TOKENS or mot_val > MAX_MAX_OUTPUT_TOKENS:
            raise ValueError(
                f"max_output_tokens must be an integer between {MIN_MAX_OUTPUT_TOKENS} and {MAX_MAX_OUTPUT_TOKENS}."
            )
        explicit_max_output_tokens = mot_val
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
    prior_tool_calls = 0
    prior_task_cost_usd = 0.0
    prior_tool_history: list[dict[str, Any]] = []
    ckpt_att_paths: list[str] = []
    caller_passed_attachments: list[str] | None = list(attachment_paths) if attachment_paths is not None else None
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
        ckpt_att_paths = [str(p) for p in (ckpt.get("attachment_paths") or []) if str(p).strip()]
        if attachment_paths is None and ckpt_att_paths:
            attachment_paths = [p for p in ckpt_att_paths if Path(p).exists()]
        prior_turns_run = int(ckpt.get("turns_run") or 0)
        prior_task_cost_usd = float(ckpt.get("task_cost_usd") or 0.0)
        prior_tool_history = list(ckpt.get("tool_history") or [])
        prior_tool_calls = int(
            ckpt.get("tool_calls") if ckpt.get("tool_calls") is not None else len(prior_tool_history)
        )
    elif not (task or "").strip():
        raise ValueError("Either 'task' or 'resume_task_id' must be provided.")

    budget_scope = "segment"
    effective_segment_budget_usd = task_budget_val
    if ckpt is not None:
        prior_stop_reason = str(ckpt.get("stop_reason") or "")
        if prior_stop_reason != "task_budget_reached" and prior_task_cost_usd < task_budget_val - 1e-9:
            budget_scope = "cumulative_remaining"
            effective_segment_budget_usd = max(0.0, task_budget_val - prior_task_cost_usd)

    active_mode = req_mode
    requested_tier = req_service_tier
    eff_disable_tools = bool(disable_tools or (ckpt.get("disable_tools") if ckpt else False))
    eff_concise = bool(concise or (ckpt.get("concise") if ckpt else False))
    if explicit_max_output_tokens is not None:
        effective_max_output_tokens = explicit_max_output_tokens
    elif ckpt is not None and ckpt.get("max_output_tokens"):
        effective_max_output_tokens = max(
            MIN_MAX_OUTPUT_TOKENS,
            min(MAX_MAX_OUTPUT_TOKENS, int(ckpt["max_output_tokens"])),
        )
    else:
        effective_max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

    profile = resolve_model_profile(model_alias)
    model_id = profile["model_id"]
    thinking_level = profile["thinking_level"]
    profile_label = profile["label"]
    footer_profile_label = profile_label if active_mode == "full" else f"{profile_label} [{active_mode}]"

    system_instruction = get_system_instruction(
        active_mode,
        disable_tools=eff_disable_tools,
        concise=eff_concise,
    )
    if eff_disable_tools:
        mode_tools: list[types.Tool] | None = None
        allowed_tools: frozenset[str] = frozenset()
    else:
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
                    "No Gemini API key configured. Set GEMINI_API_KEY (or store a Paid-tier AI Studio key "
                    "in macOS Keychain service 'antigravity-api-brain-gemini')."
                ),
            }

    task_id = _validate_task_id(task_id_override) if (task_id_override and task_id_override.strip()) else (resumed_from_id or uuid.uuid4().hex[:12])
    original_task = str(ckpt.get("task") or task).strip() if ckpt else task.strip()
    user_prompt_chars = len(original_task)

    def _build_digest_resume_contents() -> tuple[list[types.Content], list[str]]:
        assert ckpt is not None
        p_txt = _build_resume_prompt(ckpt, follow_up_task=task, workspace=workspace)
        u_parts: list[types.Part] = [types.Part.from_text(text=p_txt)]
        merged_raw_atts: list[str] = [p for p in ckpt_att_paths if Path(p).exists()]
        if caller_passed_attachments:
            for raw_a in caller_passed_attachments:
                if str(raw_a or "").strip():
                    merged_raw_atts.append(str(raw_a))
        dedup_atts: list[str] = []
        seen_att_set: set[str] = set()
        for ra in merged_raw_atts:
            cand_p = Path(ra).expanduser()
            if not cand_p.is_absolute() and workspace:
                cand_p = Path(workspace).expanduser() / cand_p
            try:
                key = str(cand_p.resolve())
            except OSError:
                key = str(cand_p)
            if key not in seen_att_set:
                seen_att_set.add(key)
                dedup_atts.append(ra)
        a_parts, eff_atts = _load_attachment_parts(dedup_atts, workspace=workspace)
        u_parts.extend(a_parts)
        return [types.Content(role="user", parts=u_parts)], eff_atts

    replayed_prior_turns = False
    replayed_turns_count = 0
    if ckpt is not None:
        rehydrate_paths = list(ckpt_att_paths)
        if caller_passed_attachments:
            for raw_a in caller_passed_attachments:
                if str(raw_a or "").strip():
                    rehydrate_paths.append(str(raw_a))
        rehydrated_set: set[str] = set()
        replayed_contents = (
            _deserialize_contents(
                ckpt.get("conversation_turns"),
                attachment_paths=rehydrate_paths,
                workspace=workspace,
                _rehydrated_paths_out=rehydrated_set,
            )
            if ckpt.get("conversation_turns")
            else None
        )
        if replayed_contents is not None:
            replayed_prior_turns = True
            replayed_turns_count = len(replayed_contents)
            contents = replayed_contents
            prior_stop = str(ckpt.get("stop_reason") or "checkpoint")
            follow = (task or "").strip()
            if follow:
                replay_notice = (
                    f"[System notice: Resuming from checkpoint '{resumed_from_id}' after {prior_turns_run} prior turn(s) "
                    f"(prior stop_reason='{prior_stop}'). All prior conversation turns and tool results above are verbatim. "
                    f"Do NOT repeat already completed steps; continue seamlessly with these follow-up instructions:]\n{follow}"
                )
            else:
                replay_notice = (
                    f"[System notice: Resuming from checkpoint '{resumed_from_id}' after {prior_turns_run} prior turn(s) "
                    f"(prior stop_reason='{prior_stop}'). All prior conversation turns and tool results above are verbatim. "
                    "Continue seamlessly from the exact state above — do NOT repeat already completed steps; finish the remaining work cleanly.]"
                )
            _append_user_notice_to_contents(contents, replay_notice)

            existing_att_resolved: set[str] = set(rehydrated_set)
            effective_attachment_paths: list[str] = []
            for p_str in ckpt_att_paths:
                p_obj = Path(p_str).expanduser()
                try:
                    p_res = str(p_obj.resolve())
                except OSError:
                    p_res = str(p_obj)
                existing_att_resolved.add(p_res)
                if Path(p_res).exists() and p_res not in effective_attachment_paths:
                    effective_attachment_paths.append(p_res)
            for rh_p in sorted(rehydrated_set):
                if rh_p not in effective_attachment_paths:
                    effective_attachment_paths.append(rh_p)

            if caller_passed_attachments:
                newly_passed_raw: list[str] = []
                for raw_a in caller_passed_attachments:
                    raw_s = str(raw_a or "").strip()
                    if not raw_s:
                        continue
                    cand_p = Path(raw_s).expanduser()
                    if not cand_p.is_absolute() and workspace:
                        cand_p = Path(workspace).expanduser() / cand_p
                    try:
                        cand_res = str(cand_p.resolve())
                    except OSError:
                        cand_res = str(cand_p)
                    if cand_res not in existing_att_resolved:
                        existing_att_resolved.add(cand_res)
                        newly_passed_raw.append(raw_s)
                if newly_passed_raw:
                    new_att_parts, new_resolved = _load_attachment_parts(newly_passed_raw, workspace=workspace)
                    if new_att_parts:
                        last_parts = list(getattr(contents[-1], "parts", None) or [])
                        last_parts.extend(new_att_parts)
                        contents[-1] = types.Content(role="user", parts=last_parts)
                    for nr in new_resolved:
                        if nr not in effective_attachment_paths:
                            effective_attachment_paths.append(nr)
        else:
            contents, effective_attachment_paths = _build_digest_resume_contents()
    else:
        prompt_text = task.strip()
        if workspace:
            prompt_text = f"Workspace directory: {workspace}\n\n{prompt_text}"
        user_parts: list[types.Part] = [types.Part.from_text(text=prompt_text)]
        att_parts, effective_attachment_paths = _load_attachment_parts(attachment_paths, workspace=workspace)
        user_parts.extend(att_parts)
        contents = [types.Content(role="user", parts=user_parts)]

    tot_uncached_in = 0
    tot_cached_in = 0
    tot_out = 0
    tot_think = 0
    tot_cost = 0.0
    turns_run = 0
    untracked_aborted_attempts = 0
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
    starvation_recovery_used = False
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

    def _wall_exhausted_for_retry(tier_str: str) -> bool:
        eff_w = _effective_wall_sec(tier_str)
        rem_w = eff_w - (time.monotonic() - start_wall)
        if rem_w <= 0:
            return True
        if eff_w >= 30.0 and rem_w < float(MIN_SERVER_TIMEOUT_SEC):
            return True
        return False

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
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        streaming: bool = True,
        is_wrapup: bool = False,
        force_tool_none: bool = False,
    ) -> tuple[types.GenerateContentConfig, float, float]:
        # Keep `tools=mode_tools`, `tool_config=None`, and `thinking_level` identical on the primary
        # wrap-up turn to preserve Gemini's ~95% implicit prompt cache prefix and full reasoning depth.
        # Only set FunctionCallingConfigMode.NONE when explicitly forced (fallback retry if the model
        # ignores the no-tools notice and emits tool calls with empty visible text).
        idle_sec, server_cap_sec = _compute_timeouts(tier_str, is_wrapup=is_wrapup)
        http_timeout_ms = max(1000, int(math.ceil((idle_sec if streaming else server_cap_sec) * 1000.0)))
        server_timeout_hdr = str(max(MIN_SERVER_TIMEOUT_SEC, int(math.ceil(server_cap_sec))))
        eff_thinking = thinking_level
        # NOTE: Do NOT set FunctionCallingConfig.stream_function_call_arguments here.
        # In google-genai 3.8.0 (google/genai/models.py:1227-1231), stream_function_call_arguments is ONLY
        # supported in Gemini Enterprise Agent Platform mode and raises ValueError on Gemini Developer API (mldev).
        tool_cfg = (
            types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode.NONE,
                )
            )
            if (force_tool_none and bool(mode_tools))
            else None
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
        attempt_contents: list[types.Content] | None = None,
        is_wrapup: bool = False,
        force_tool_none: bool = False,
    ) -> tuple[Any | None, Exception | None, float, float, dict[str, Any]]:
        """Execute one API attempt (async streaming with instant watchdog when available, sync stream/fallback otherwise).

        Returns: (response, error, total_elapsed_sec, ttfc_sec, attempt_meta)
        """
        nonlocal untracked_aborted_attempts
        eff_contents = attempt_contents if attempt_contents is not None else contents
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
            is_wrapup=is_wrapup,
            force_tool_none=force_tool_none,
        )

        t0 = time.monotonic()
        if not use_stream:
            empty_meta = {
                "chunks_received": 0,
                "thought_chars": 0,
                "output_chars": 0,
                "post_thought_idle_timeout": False,
            }
            try:
                resp = attempt_client.models.generate_content(
                    model=model_id,
                    contents=eff_contents,
                    config=cfg,
                )
                el = max(0.0, time.monotonic() - t0)
                return resp, None, el, el, empty_meta
            except Exception as exc:
                el = max(0.0, time.monotonic() - t0)
                return None, exc, el, el, empty_meta
            finally:
                if owns_client:
                    try:
                        attempt_client.close()
                    except Exception:
                        pass

        state: dict[str, Any] = {
            "last_chunk_mono": t0,
            "watchdog_reason": "",
            "chunks_received": 0,
            "thought_chars": 0,
            "output_chars": 0,
            "has_function_call": False,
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
                    if getattr(part, "function_call", None) is not None:
                        state["has_function_call"] = True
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

        def _build_stream_attempt_meta(err_obj: Exception | None) -> dict[str, Any]:
            nonlocal untracked_aborted_attempts
            if err_obj is not None and state["chunks_received"] > 0:
                untracked_aborted_attempts += 1
            wd_r = str(state["watchdog_reason"] or "")
            err_low = str(err_obj or "").lower()
            is_idle_to = (
                err_obj is not None
                and not _is_cancelled()
                and wd_r != "cancelled"
                and wd_r != "turn_timeout"
                and "turn_timeout" not in err_low
                and (wd_r == "idle_timeout" or _is_timeout_error(err_obj))
            )
            post_thought_idle = bool(
                is_idle_to
                and state["thought_chars"] > 0
                and state["output_chars"] == 0
                and not state["has_function_call"]
            )
            return {
                "chunks_received": int(state["chunks_received"]),
                "thought_chars": int(state["thought_chars"]),
                "output_chars": int(state["output_chars"]),
                "post_thought_idle_timeout": post_thought_idle,
            }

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
                        contents=eff_contents,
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
            return resp, err, total_el, eff_ttfc, _build_stream_attempt_meta(err)

        # Sync streaming path (used by lightweight synchronous mock clients in tests)
        err: Exception | None = None
        resp: Any | None = None
        try:
            stream_iter = attempt_client.models.generate_content_stream(
                model=model_id,
                contents=eff_contents,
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
        return resp, err, total_el, eff_ttfc, _build_stream_attempt_meta(err)

    def _call_with_retry(
        *,
        active_tier: str,
        allow_tools: bool,
        max_output_tokens: int,
        turn_num: int,
        is_wrapup: bool = False,
        force_tool_none: bool = False,
    ) -> tuple[Any | None, Exception | None, float, float]:
        resp = None
        err: Exception | None = None
        call_elapsed = 0.0
        ttfc_sec = 0.0
        steered_contents: list[types.Content] | None = None
        for attempt in range(2):
            if _is_cancelled():
                err = RuntimeError("Task cancelled.")
                break
            resp, err, call_elapsed, ttfc_sec, attempt_meta = _run_single_attempt(
                active_tier=active_tier,
                allow_tools=allow_tools,
                max_output_tokens=max_output_tokens,
                attempt_num=attempt + 1,
                turn_num=turn_num,
                attempt_contents=steered_contents,
                is_wrapup=is_wrapup,
                force_tool_none=force_tool_none,
            )
            if err is None:
                break
            if _is_cancelled():
                break
            if (not is_wrapup) and _wall_exhausted_for_retry(active_tier):
                break
            # On Flex queue timeout, skip a second Flex wait so caller upgrades to Standard immediately
            if active_tier == "flex" and _is_timeout_error(err):
                break
            if attempt == 0 and _is_transient_api_error(err):
                if allow_tools and attempt_meta.get("post_thought_idle_timeout"):
                    transient_copy = list(contents)
                    _append_user_notice_to_contents(transient_copy, POST_THOUGHT_IDLE_RETRY_NOTICE)
                    steered_contents = transient_copy
                _emit_progress(
                    "retrying_api",
                    turn=turn_num,
                    attempt=2,
                    active_service_tier=active_tier,
                    error=str(err)[:240],
                    chunks_received=int(attempt_meta.get("chunks_received", 0)),
                    thought_chars=int(attempt_meta.get("thought_chars", 0)),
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
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        turn_num: int = 0,
        is_wrapup: bool = False,
        force_tool_none: bool = False,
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
            is_wrapup=is_wrapup,
            force_tool_none=force_tool_none,
        )
        if (
            err is not None
            and not _is_cancelled()
            and active == "flex"
            and _is_transient_api_error(err)
            and not flex_upgraded_to_standard
            and (is_wrapup or not _wall_exhausted_for_retry("standard"))
        ):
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
                    is_wrapup=is_wrapup,
                    force_tool_none=force_tool_none,
                )
        elif err is None and active == "flex" and not is_wrapup and not flex_upgraded_to_standard:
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
            if replayed_prior_turns:
                # serialized_turns ALREADY includes the replayed prior turns — do not duplicate!
                combined_turns = _trim_serialized_turns_safely(serialized_turns)
            else:
                combined_turns = _trim_serialized_turns_safely(
                    list(ckpt.get("conversation_turns") or []) + serialized_turns
                )
        else:
            combined_turns = _trim_serialized_turns_safely(serialized_turns)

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
            "max_output_tokens": effective_max_output_tokens,
            "disable_tools": eff_disable_tools,
            "concise": eff_concise,
            "flex_upgraded_to_standard": flex_upgraded_to_standard,
            "flex_upgrade_reason": flex_upgrade_reason,
            "workspace": workspace,
            "attachment_paths": effective_attachment_paths,
            "task_cost_usd": round(prior_task_cost_usd + tot_cost, 6),
            "turns_run": prior_turns_run + turns_run,
            "tool_calls": prior_tool_calls + tool_calls_executed,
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
        cum_err_cost = (prior_task_cost_usd + tot_cost) if (resumed_from_id and prior_task_cost_usd > 0) else None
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
            cumulative_task_cost_usd=cum_err_cost,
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
        if untracked_aborted_attempts > 0:
            payload_err["untracked_aborted_attempts"] = untracked_aborted_attempts
        if err_ckpt_path is not None:
            payload_err["resume_task_id"] = task_id
            payload_err["checkpoint_path"] = str(err_ckpt_path)
        if resumed_from_id:
            payload_err["resumed_from_task_id"] = resumed_from_id
            payload_err["resume_mode"] = "structured_replay" if replayed_prior_turns else "digest_fallback"
            payload_err["prior_turns_run"] = prior_turns_run
            payload_err["cumulative_turns_run"] = prior_turns_run + turns_run
            payload_err["prior_tool_calls"] = prior_tool_calls
            payload_err["cumulative_tool_calls"] = prior_tool_calls + tool_calls_executed
            payload_err["prior_task_cost_usd"] = round(prior_task_cost_usd, 4)
            payload_err["cumulative_task_cost_usd"] = round(prior_task_cost_usd + tot_cost, 4)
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
        if tot_cost >= effective_segment_budget_usd - 1e-9:
            stop_reason = "task_budget_reached"
            break
        eff_wall_pre = _effective_wall_sec(dec.tier)
        rem_wall_pre = eff_wall_pre - (time.monotonic() - start_wall)
        if turn > 1 and (rem_wall_pre <= 0 or (eff_wall_pre >= 30.0 and rem_wall_pre < float(MIN_SERVER_TIMEOUT_SEC))):
            stop_reason = "wall_timeout"
            break

        _emit_progress("calling_api", turn=turn, attempt=1, active_service_tier=dec.tier)
        response, last_err, active_tier = _invoke_with_flex_reliability_upgrade(
            dec.tier,
            allow_tools=not eff_disable_tools,
            max_output_tokens=effective_max_output_tokens,
            turn_num=turn,
        )
        if (
            (last_err is not None or response is None)
            and replayed_prior_turns
            and turns_run == 0
            and ckpt is not None
            and last_err is not None
            and not _is_cancelled()
            and _is_invalid_argument_400_error(last_err)
        ):
            # Single-shot fallback to compressed digest if first replayed call is rejected with HTTP 400 / INVALID_ARGUMENT
            replayed_prior_turns = False
            replayed_turns_count = 0
            _emit_progress(
                "resume_replay_fallback",
                turn=turn,
                active_service_tier=dec.tier,
                error=str(last_err)[:240],
            )
            contents, effective_attachment_paths = _build_digest_resume_contents()
            response, last_err, active_tier = _invoke_with_flex_reliability_upgrade(
                dec.tier,
                allow_tools=not eff_disable_tools,
                max_output_tokens=effective_max_output_tokens,
                turn_num=turn,
            )
        if last_err is not None or response is None:
            if _is_cancelled():
                stop_reason = "cancelled"
                break
            if (
                last_err is not None
                and _is_timeout_error(last_err)
                and turns_run > 0
                and _wall_exhausted_for_retry(active_tier)
            ):
                stop_reason = "wall_timeout"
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
                        allow_tools=not eff_disable_tools,
                        max_output_tokens=effective_max_output_tokens,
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

        # One-shot auto-recovery if a caller-supplied max_output_tokens cap starved thinking into MAX_TOKENS
        if (
            not starvation_recovery_used
            and effective_max_output_tokens < DEFAULT_MAX_OUTPUT_TOKENS
            and finish_reason == "MAX_TOKENS"
            and not fcs
            and (not vis_text.strip() or th_tok >= 0.75 * effective_max_output_tokens)
            and not _is_cancelled()
            and not _wall_exhausted_for_retry(active_tier)
        ):
            rec_dec = led.decide_tier(service_tier=active_tier)
            if rec_dec.allowed and tot_cost < effective_segment_budget_usd - 1e-9:
                starvation_recovery_used = True
                prev_cap = effective_max_output_tokens
                effective_max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS
                _emit_progress(
                    "max_tokens_starvation_recovery",
                    turn=turn,
                    active_service_tier=rec_dec.tier,
                    previous_max_output_tokens=prev_cap,
                    new_max_output_tokens=effective_max_output_tokens,
                    thoughts_tokens=th_tok,
                )
                r_resp, r_err, r_tier = _invoke_with_flex_reliability_upgrade(
                    rec_dec.tier,
                    allow_tools=not eff_disable_tools,
                    max_output_tokens=effective_max_output_tokens,
                    turn_num=turn,
                )
                if r_err is None and r_resp is not None:
                    _rp, r_th, _rv, _rc = _record_turn_usage(r_resp, r_tier)
                    peak_think_tokens = max(peak_think_tokens, r_th)
                    response = r_resp
                    active_tier = r_tier
                    fcs = _extract_function_calls(response)
                    vis_text = _extract_visible_text(response)
                    finish_reason = _extract_finish_reason(response)
                elif _is_cancelled():
                    stop_reason = "cancelled"
                    break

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
                elif fname == "generate_image":
                    try:
                        img_prompt = str(fargs.get("prompt") or "").strip()
                        raw_out_p = str(fargs.get("output_path") or "").strip()
                        img_model = str(fargs.get("model") or "gemini-3-pro-image").strip()
                        if img_model.startswith("models/"):
                            img_model = img_model[len("models/"):]
                        if img_model not in ("gemini-3-pro-image", "gemini-3.1-flash-image"):
                            result = {"error": f"Unsupported image model '{img_model}'. Choose 'gemini-3-pro-image' or 'gemini-3.1-flash-image'."}
                        elif not img_prompt or not raw_out_p:
                            result = {"error": "Both 'prompt' and 'output_path' are required for generate_image."}
                        else:
                            img_dec = led.decide_tier(service_tier="standard")
                            if not img_dec.allowed:
                                result = {"error": "Daily Paid API spend limit reached; cannot call generate_image."}
                            elif tot_cost >= effective_segment_budget_usd - 1e-9:
                                result = {"error": "Per-task API budget reached; cannot call generate_image."}
                            else:
                                out_p = Path(raw_out_p).expanduser()
                                if not out_p.is_absolute() and workspace:
                                    out_p = Path(workspace).expanduser() / out_p
                                out_p = out_p.resolve()
                                img_parts: list[types.Part] = []
                                ref_list = fargs.get("reference_images") or []
                                ref_err: str | None = None
                                if isinstance(ref_list, list):
                                    for rraw in ref_list:
                                        rp = Path(str(rraw)).expanduser()
                                        if not rp.is_absolute() and workspace:
                                            rp = Path(workspace).expanduser() / rp
                                        rp = rp.resolve()
                                        if not rp.is_file():
                                            ref_err = f"Reference image not found: {rraw}"
                                            break
                                        rmime, _ = mimetypes.guess_type(str(rp))
                                        img_parts.append(types.Part.from_bytes(data=rp.read_bytes(), mime_type=rmime or "image/png"))
                                if ref_err:
                                    result = {"error": ref_err}
                                else:
                                    img_parts.append(types.Part.from_text(text=img_prompt))
                                    aspect = str(fargs.get("aspect_ratio") or "").strip()
                                    icfg = types.ImageConfig(aspect_ratio=aspect) if aspect else None
                                    img_to_ms = max(15_000, int(min(180.0, max(15.0, rem_wall)) * 1000))
                                    img_client = (
                                        genai.Client(api_key=resolved_api_key)
                                        if caller_supplied_client is None
                                        else caller_supplied_client
                                    )
                                    img_resp = img_client.models.generate_content(
                                        model=img_model,
                                        contents=img_parts,
                                        config=types.GenerateContentConfig(
                                            http_options=types.HttpOptions(timeout=img_to_ms),
                                            response_modalities=["TEXT", "IMAGE"],
                                            image_config=icfg,
                                        ),
                                    )
                                    um_i = getattr(img_resp, "usage_metadata", None)
                                    pi_tok = int(getattr(um_i, "prompt_token_count", 0) or 0) if um_i else 0
                                    ci_tok = int(getattr(um_i, "cached_content_token_count", 0) or 0) if um_i else 0
                                    candi_tok = int(getattr(um_i, "candidates_token_count", 0) or 0) if um_i else 0
                                    thi_tok = int(getattr(um_i, "thoughts_token_count", 0) or 0) if um_i else 0
                                    toti_tok = int(getattr(um_i, "total_token_count", 0) or 0) if um_i else 0
                                    icost, i_unc, i_cac, _ = compute_turn_cost_usd(
                                        img_model, "standard", pi_tok, ci_tok, candi_tok, thi_tok, total_tokens=toti_tok
                                    )
                                    img_bytes: bytes | None = None
                                    img_mime = "image/png"
                                    txt_chunks: list[str] = []
                                    for cand_i in getattr(img_resp, "candidates", None) or []:
                                        cont_i = getattr(cand_i, "content", None)
                                        for pt_i in (getattr(cont_i, "parts", None) or []):
                                            inl = getattr(pt_i, "inline_data", None)
                                            if inl is not None and getattr(inl, "data", None):
                                                raw_d = inl.data
                                                img_bytes = raw_d if isinstance(raw_d, (bytes, bytearray)) else bytes(raw_d)
                                                img_mime = str(getattr(inl, "mime_type", None) or "image/png")
                                            elif getattr(pt_i, "text", None) and not getattr(pt_i, "thought", False):
                                                txt_chunks.append(str(pt_i.text))
                                    if img_bytes and icost < 0.01:
                                        # Ensure image output billing floor (~1,120 image tokens on Pro / Flash image) if token count omitted
                                        floor_usd = 0.134 if img_model == "gemini-3-pro-image" else 0.067
                                        icost = max(icost, floor_usd)
                                    led.record_call(
                                        task_id=task_id,
                                        turn_idx=turns_run,
                                        model_id=img_model,
                                        thinking_level="image",
                                        service_tier="standard",
                                        uncached_in_tokens=i_unc,
                                        cached_in_tokens=i_cac,
                                        output_tokens=candi_tok,
                                        thoughts_tokens=thi_tok,
                                        cost_usd=icost,
                                        task_preview=f"[generate_image] {img_prompt[:160]}",
                                        conversation_id=conversation_id,
                                    )
                                    tot_cost += icost
                                    tot_uncached_in += i_unc
                                    tot_cached_in += i_cac
                                    tot_out += candi_tok
                                    tot_think += thi_tok
                                    if not img_bytes:
                                        result = {
                                            "error": "Model returned no image bytes.",
                                            "text": "\n".join(txt_chunks).strip(),
                                            "cost_usd": round(icost, 4),
                                        }
                                    else:
                                        out_p.parent.mkdir(parents=True, exist_ok=True)
                                        tmp_img = out_p.parent / f".{out_p.name}.{os.getpid()}.tmp"
                                        tmp_img.write_bytes(bytes(img_bytes))
                                        os.replace(tmp_img, out_p)
                                        result = {
                                            "status": "ok",
                                            "output_path": str(out_p),
                                            "mime_type": img_mime,
                                            "bytes": len(img_bytes),
                                            "model": img_model,
                                            "cost_usd": round(icost, 4),
                                            "text": "\n".join(txt_chunks).strip(),
                                        }
                    except Exception as exc:
                        result = {"error": f"generate_image failed: {exc}"}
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
                    "args_preview": json.dumps(_json_safe(fargs, max_str=200, max_list=50), sort_keys=True)[:240],
                    "is_error": is_err,
                    "result_preview": json.dumps(_json_safe(result, max_str=200, max_list=50), default=str)[:240],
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
        if tot_cost >= effective_segment_budget_usd - 1e-9:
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
                f"[System notice: FINAL WRAP-UP TURN — DO NOT CALL ANY TOOLS OR FUNCTIONS. "
                f"Stopping early due to '{stop_reason}'. "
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
                wrap_max_out = min(wrap_max_out, effective_max_output_tokens)
                # Primary wrap-up keeps tool_config=None to preserve ~95% implicit prompt cache prefix
                w_resp, w_err, w_tier = _invoke_with_flex_reliability_upgrade(
                    eff_wrap_tier,
                    allow_tools=False,
                    max_output_tokens=wrap_max_out,
                    turn_num=turns_run + 1,
                    is_wrapup=True,
                    force_tool_none=False,
                )
                if w_err is None and w_resp is not None:
                    _wp, w_th, _wv, _wc = _record_turn_usage(w_resp, w_tier)
                    w_fcs = _extract_function_calls(w_resp)
                    w_text = _extract_visible_text(w_resp)
                    w_finish = _extract_finish_reason(w_resp)
                    w_starved = (
                        wrap_max_out < DEFAULT_MAX_OUTPUT_TOKENS
                        and w_finish == "MAX_TOKENS"
                        and not w_fcs
                        and (not w_text.strip() or w_th >= 0.75 * wrap_max_out)
                    )
                    w_ignored_no_tools = bool(w_fcs) and not w_text.strip()
                    if (w_ignored_no_tools or w_starved) and not _is_cancelled():
                        retry_wrap_out = DEFAULT_MAX_OUTPUT_TOKENS if w_starved else wrap_max_out
                        retry_force_none = w_ignored_no_tools
                        if w_starved:
                            _emit_progress(
                                "max_tokens_starvation_recovery",
                                turn=turns_run + 1,
                                active_service_tier=w_tier,
                                previous_max_output_tokens=wrap_max_out,
                                new_max_output_tokens=retry_wrap_out,
                                thoughts_tokens=w_th,
                                is_wrapup=True,
                            )
                        w_resp2, w_err2, w_tier2 = _invoke_with_flex_reliability_upgrade(
                            w_tier,
                            allow_tools=False,
                            max_output_tokens=retry_wrap_out,
                            turn_num=turns_run + 1,
                            is_wrapup=True,
                            force_tool_none=retry_force_none,
                        )
                        if w_err2 is None and w_resp2 is not None:
                            _record_turn_usage(w_resp2, w_tier2)
                            w_resp = w_resp2
                            w_text = _extract_visible_text(w_resp2)
                    w_cands = getattr(w_resp, "candidates", None) or []
                    if w_cands and getattr(w_cands[0], "content", None):
                        cleaned_w = _strip_function_calls_for_wrapup_history(w_cands[0].content)
                        if cleaned_w is not None:
                            contents.append(cleaned_w)
                    if w_text:
                        final_text = w_text

        if not final_text:
            reported_spent = (prior_task_cost_usd + tot_cost) if budget_scope == "cumulative_remaining" else tot_cost
            final_text = _build_early_stop_fallback_summary(
                stop_reason=stop_reason,
                task_id=task_id,
                turns_run=turns_run,
                tool_calls_executed=tool_calls_executed,
                tot_cost=reported_spent,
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
    cum_footer_cost = (prior_task_cost_usd + tot_cost) if (resumed_from_id and prior_task_cost_usd > 0) else None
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
        cumulative_task_cost_usd=cum_footer_cost,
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
        "max_output_tokens": effective_max_output_tokens,
        "disable_tools": eff_disable_tools,
        "concise": eff_concise,
        "daily_spend_usd": round(post_dec.spent_today_usd, 4),
        "daily_limit_usd": round(post_dec.effective_limit_usd, 2),
        "daily_pct_used": round(post_dec.pct_used * 100.0, 1),
        "answer": final_text,
        "footer": footer,
    }
    if untracked_aborted_attempts > 0:
        out_payload["untracked_aborted_attempts"] = untracked_aborted_attempts
    if flex_upgraded_to_standard:
        out_payload["service_tier_transition"] = "Flex->Std"
    if checkpoint_path is not None:
        out_payload["resume_task_id"] = task_id
        out_payload["checkpoint_path"] = str(checkpoint_path)
    if resumed_from_id:
        out_payload["resumed_from_task_id"] = resumed_from_id
        out_payload["resume_mode"] = "structured_replay" if replayed_prior_turns else "digest_fallback"
        if replayed_prior_turns:
            out_payload["replayed_turns"] = replayed_turns_count
        out_payload["prior_turns_run"] = prior_turns_run
        out_payload["cumulative_turns_run"] = prior_turns_run + turns_run
        out_payload["prior_tool_calls"] = prior_tool_calls
        out_payload["cumulative_tool_calls"] = prior_tool_calls + tool_calls_executed
        out_payload["prior_task_cost_usd"] = round(prior_task_cost_usd, 4)
        out_payload["cumulative_task_cost_usd"] = round(prior_task_cost_usd + tot_cost, 4)
        out_payload["budget_scope"] = budget_scope
        out_payload["effective_segment_budget_usd"] = round(effective_segment_budget_usd, 4)
    if stopped_by_limit:
        out_payload["message"] = (
            "Daily API spend cap reached mid-task; inspect workspace state, complete any remaining steps "
            "using Ultra end-to-end (or bump today's limit and resume with resume_task_id), and echo the footer line verbatim."
        )
    return out_payload
