# api-brain-mcp

Local stdio MCP server providing unthrottled Raw Paid Gemini API execution (`gemini-4-neon` `xhigh` and `gemini-4-carbon` `high`) for Antigravity, with Ultra-only CUA delegation, bounded HTTP timeouts & Flex queue-stall auto-upgrade, cache-preserving early-stop wrap-ups, non-blocking async job lifecycle, session-sticky pinning, cross-session telemetry isolation, and `full` / `plan` / `verify` execution modes.

## Operating Model & Routing Flags
- **Default**: Antigravity Ultra end-to-end (`$0` API spend).
- **Full-Task Flags (`mode="full"`)**:
  - `neon:` / `api:` → `model="neon_xhigh", mode="full"` (`gemini-4-neon`, `thinking_level=xhigh`)
  - `carbon:` → `model="carbon_high", mode="full"` (`gemini-4-carbon`, `thinking_level=high`)
  - Ultra is used ONLY for Chrome/macOS GUI CUA steps delegated via `delegate_cua_to_ultra` (`agy -p --model gemini-4-neon-high`, marked `API_BRAIN_SUBAGENT=1` so the global Stop hook skips it).
- **Service Tier Overrides (`service_tier`)**:
  - `auto` (default): `<80%` daily limit → `Standard`, `80–100%` → `Flex (-50%)`, `100%` → hard stop & Ultra fallback.
  - `neon flex:` / `carbon flex:` / `(flex)` → `service_tier="flex"` (forces Flex `-50%` even below `80%` daily limit; still hard-stops at `100%`).
  - `neon std:` / `carbon std:` / `(std)` → `service_tier="standard"` (forces Standard even between `80–100%` daily limit; still hard-stops at `100%`).
  - **Automatic `Flex->Std` Reliability, Queue-Stall & Intelligence Upgrade** (while `<100%` daily limit):
    - *Bounded HTTP timeouts & queue stalls*: Every API turn sets `HttpOptions(timeout=...)` (`120s` Flex, `240s` Standard, bounded by remaining `max_wall_sec`; dedicated `60s` wrap-up timeout). Flex timeouts skip a second 120s Flex wait and upgrade immediately to `Standard`; 2 consecutive slow Flex turns (`>=75s`) also auto-upgrade remaining turns to `Standard`.
    - *Reliability*: Fast transient `429`/`503`/`500`/`502`/`504`/`UNAVAILABLE`/`RESOURCE_EXHAUSTED`/`DEADLINE_EXCEEDED` errors do 1 fast Flex retry before upgrading to `Standard`.
    - *Diminished intelligence*: Detects empty/abnormally truncated final answers, thinking collapse, sustained thinking depth drops, or quality stumbles, upgrading to `Standard` and surfacing `Flex->Std` in the telemetry footer & payload.
- **Plan-and-Verify Modes (`mode="plan"` / `mode="verify"`)**:
  - `neon plan:` / `carbon plan:`:
    1. `mode="plan"` (**Read-only Chief Architect**): exposes ONLY `read_file`, `list_dir`, `search_files`, and read-only `cua_driver_call`; returns an exact numbered **Execution Plan + Acceptance Criteria**.
    2. Ultra executes the plan end-to-end at `$0` API cost.
    3. `mode="verify"` (**Read-only Independent Verifier/Auditor**): exposes `read_file`, `list_dir`, `search_files`, `run_command` (for tests/linters/`git diff`), and read-only `cua_driver_call`; returns `VERDICT: PASS` or `VERDICT: FAIL` with exact defect fixes.
- **Non-Blocking Async Job Lifecycle & Session-Sticky Pinning**:
  - `api_brain_start` launches a task asynchronously and returns `job_id` immediately; `api_brain_poll(job_id, wait_sec=25)` streams live turn/tool/cost progress and returns the final result; `api_brain_cancel(job_id)` cooperatively cancels execution, terminates child process groups, and saves a resumable checkpoint at `$0` extra API cost. (`api_brain_run` remains 100% backwards-compatible for synchronous runs.)
  - `api_brain_session_pin(conversation_id, model, mode, service_tier, clear=False)` persists sticky per-conversation API settings in SQLite (`session_pins`).
- **Real Termination Controls, Cache-Preserving Wrap-Up & Non-Destructive Checkpoints**:
  - `task_budget_usd` (default `$10.00`): hard per-task USD cap (always also respects the global daily limit).
  - `max_wall_sec` (default `900` = 15 min on Standard, `1800` = 30 min on Flex): wall-clock cap (also bounds local tool timeouts).
  - `max_turns` (default `450`, clamped `1..600`): high last-resort safety fuse.
  - **Cache-preserving wrap-up**: early-stop wrap-up keeps `tools=mode_tools` byte-identical (preserving 95% implicit cache hits), disables calls via `FunctionCallingConfigMode.NONE`, lowers thinking to `LOW`, and sets `max_output_tokens=16384`.
  - **Non-destructive checkpoints & resume**: early stops and multi-turn `api_error`s save `0600` checkpoints to `checkpoints/<task_id>.json`, archiving prior segments to `<task_id>.segN.json` and preserving `prior_summaries`, `conversation_turns`, and `attachment_paths`. Resume via `resume <task_id>`.
- **Cross-Session Telemetry Isolation & SQLite Hygiene**:
  - `api_calls` tracks `conversation_id` so concurrent chats never bleed into each other's `[Usage | ...]` footer, and cross-midnight local-timezone turns retain pre-midnight spend.
  - SQLite connections close deterministically on every call (`0600` on `.db`, `-wal`, `-shm`) and `get_api_key()` uses a 5s timeout + 60s TTL cache.

## Key Storage
- Stored strictly in macOS Keychain under service `antigravity-api-brain-gemini` (never stored in plaintext files).

## Tools
- `api_brain_run(task, model, workspace, attachment_paths, mode, service_tier, task_budget_usd, max_wall_sec, max_turns, resume_task_id, conversation_id)`
- `api_brain_start(task, model, workspace, attachment_paths, mode, service_tier, task_budget_usd, max_wall_sec, max_turns, resume_task_id, conversation_id)`
- `api_brain_poll(job_id, wait_sec)`
- `api_brain_cancel(job_id, cancel_all)`
- `api_brain_session_pin(conversation_id, model, mode, service_tier, clear)`
- `api_brain_turn_stats(conversation_id, api_task_id)`
- `api_brain_status(conversation_id)`
- `api_brain_set_budget(daily_limit_usd, bump_today_usd, flex_threshold_pct)`
- `api_brain_ping(model, service_tier, conversation_id)`
