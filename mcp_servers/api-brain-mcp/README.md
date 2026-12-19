# autobot-api-brain-mcp (`api-brain-mcp` `v2.4.0`)

Local stdio MCP server providing budget-capped, unthrottled Raw Paid Gemini API execution (`gemini-4-neon` `xhigh` and `gemini-4-carbon` `high`) for **any MCP client** (Claude Code, Gemini CLI, Cursor, Windsurf, Cline, Goose, or Google Antigravity) on **macOS, Linux, and Windows**. Includes **"Full Stays Full"** native Google Workspace CLI shims (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar`), local MCP server bridge (`mcp_server_call`), native Paid Gemini Image generation (`generate_image`), pure-CUA `$0` Ultra delegation (`delegate_cua_to_ultra`), SQLite WAL daily spend caps, automatic `80%` Flex (`-50%`) throttling, bounded HTTP timeouts & Flex queue-stall auto-upgrade, cache-preserving full-depth wrap-ups, 1-shot `MAX_TOKENS` thinking-starvation recovery, structured multi-turn checkpoint replay, session-sticky pinning, and `full` / `plan` / `verify` execution modes.

<!-- mcp-name: io.github.demeyer1/api-brain-mcp -->

## Quick Start (Any MCP Client — No Antigravity Required)

### Option A — Run via `uvx` (macOS / Linux / Windows)
```bash
# Offline keyless check ($0, no API key required)
uvx --from "git+https://github.com/demeyer1/autobot-gemini.git#subdirectory=mcp_servers/api-brain-mcp" \
  autobot-api-brain-mcp --status

# Add to Claude Code
claude mcp add api-brain -e GEMINI_API_KEY="$GEMINI_API_KEY" -- \
  uvx --from "git+https://github.com/demeyer1/autobot-gemini.git#subdirectory=mcp_servers/api-brain-mcp" \
  autobot-api-brain-mcp
```

### Option B — Generic `mcp_config.json` (Cursor, Windsurf, Gemini CLI, Cline, Claude Desktop)
```json
{
  "mcpServers": {
    "api-brain": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/demeyer1/autobot-gemini.git#subdirectory=mcp_servers/api-brain-mcp",
        "autobot-api-brain-mcp"
      ],
      "env": {
        "GEMINI_API_KEY": "YOUR_GEMINI_API_KEY"
      }
    }
  }
}
```

### Option C — Docker / OCI
```bash
# Build directly from the tagged GitHub release (works anywhere with zero registry auth)
docker build -t autobot-api-brain-mcp "https://github.com/demeyer1/autobot-gemini.git#v2.4.0:mcp_servers/api-brain-mcp"
docker run -i --rm \
  -e GEMINI_API_KEY="$GEMINI_API_KEY" \
  -v autobot-api-brain-data:/data \
  autobot-api-brain-mcp
```

## Operating Model & Routing Nuances (`v2.4.0`)
- **Default**: Antigravity Ultra end-to-end (`$0` API spend).
- **"Full Stays Full" (`mode="full"` default)**:
  - `neon:` / `api:` → `model="neon_xhigh", mode="full"` (`gemini-4-neon`, `thinking_level=xhigh`)
  - `carbon:` → `model="carbon_high", mode="full"` (`gemini-4-carbon`, `thinking_level=high`)
  - Natively executes local code/file/shell tools (`read_file`, `write_file` with `append=True`, `edit_file`, `list_dir`, `search_files`, `run_command`), authenticated Google Workspace CLIs (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar` via non-recursive `language_server plugin-cli` shims on `PATH`), local stdio MCP servers (`mcp_server_call`, e.g., `orcaslicer`), and Paid Gemini Image generation (`generate_image` on `gemini-3-pro-image` / `gemini-3.1-flash-image`).
  - Ultra (`$0`) is used **strictly** for pure interactive Chrome/macOS GUI Computer-Use steps delegated via `delegate_cua_to_ultra` (`agy -p --model gemini-4-neon-xhigh`, marked `API_BRAIN_SUBAGENT=1`).
- **Service Tier Overrides (`service_tier`) & Cache Nuance**:
  - `auto` (default): `<80%` daily limit → `Standard`, `80–100%` → `Flex (-50%)`, `100%` → hard stop & Ultra fallback.
  - `neon flex:` / `carbon flex:` / `(flex)` → `service_tier="flex"` (forces Flex `-50%` even below `80%` daily limit).
  - `neon std:` / `carbon std:` / `(std)` → `service_tier="standard"` (forces Standard even between `80–100%` daily limit; recommended for 20+ turn builds to maximize ~90–95% implicit prompt cache hits).
  - **Automatic `Flex->Std` Reliability, Queue-Stall & Intelligence Upgrade** (while `<100%` daily limit):
    - *Bounded HTTP timeouts & queue stalls*: `120s idle / 360s server` Flex, `300s idle / 600s server` Standard (`>=15s` floor & `X-Server-Timeout >= 10` to prevent HTTP 400 deadline errors). Flex queue timeouts upgrade immediately to `Standard`; 2 consecutive slow Flex turns (`TTFC >= 75s`) also auto-upgrade remaining turns to `Standard`.
    - *Diminished intelligence*: Detects empty/truncated answers or genuine thinking collapse (without false-triggering on routine tool turns) and auto-upgrades to `Standard`.
- **Explicit Plan-and-Verify Modes (`mode="plan"` / `mode="verify"`)**:
  - `neon plan:` / `carbon plan:` (triggered **only** when `plan` is explicitly requested):
    1. `mode="plan"` (**Read-only Chief Architect**): `read_file`, `list_dir`, `search_files`, read-only `cua_driver_call` → returns an exact numbered **Execution Plan + Acceptance Criteria**.
    2. Ultra executes the plan at `$0` API cost.
    3. `mode="verify"` (**Read-only Independent Auditor**): `read_file`, `list_dir`, `search_files`, `run_command` (tests/linters/`git diff`/`readonly` Workspace checks), read-only `cua_driver_call` → returns `VERDICT: PASS` or `VERDICT: FAIL`.
- **Direct Fidelity & Anti-Starvation Controls**:
  - `disable_tools=True`: omits tool schemas for direct 1-turn blind image/file audits or syntheses (never pass low `max_turns=1..4` to force 1-turn answers).
  - `concise=True`: activates the Concise Output Contract (crisp declarative sentences, zero filler padding, strict adherence to explicit word/sentence ceilings) while preserving full `HIGH`/`XHIGH` thinking depth.
  - `max_output_tokens`: defaults to `65536` full headroom; 1-shot auto-recovery lifts any lower caller-supplied cap to `65536` if `finish_reason == "MAX_TOKENS"` starves thinking.
  - Text attachments support up to `400,000` chars/file (`1,200,000` total) with explicit head (75%) + tail (25%) truncation banners; `MAX_TOOL_OUTPUT_CHARS = 64,000`.
- **Cache-Preserving Wrap-Ups & Structured Checkpoint Replay**:
  - Early stops (`task_budget_reached`, `daily_limit_reached_mid_task`, `wall_timeout`, `safety_turn_fuse`, `stuck_loop`) keep `tools=mode_tools`, `tool_config=None`, and full `HIGH`/`XHIGH` thinking on the primary wrap-up turn (`65536` tokens, `32768` on budget stops; `210s`/`420s` timeouts) to preserve ~95% implicit prompt cache hits, falling back once to `FunctionCallingConfigMode.NONE` only if the model emits tool calls with empty text.
  - Saves `0600` checkpoints (`checkpoints/<task_id>.json`, archiving prior segments to `<task_id>.segN.json`) and replays structured multi-turn history verbatim on `resume <task_id>` (with automatic 1-shot digest fallback on HTTP 400).

## Key Storage
- **Cross-OS (macOS / Linux / Windows / Docker):** Set `GEMINI_API_KEY` or `API_BRAIN_GEMINI_API_KEY` (supports `AQ.` and `AIza...` Google AI Studio keys).
- **macOS Keychain (recommended on macOS):** When env vars are unset, reads from macOS Keychain service `antigravity-api-brain-gemini` (captured via `skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt` with zero chat-log exposure).
- **State Directory:** Standalone wheel/`uvx` installs store `spend_ledger.db`, `checkpoints/`, and `jobs/` in `${XDG_DATA_HOME:-~/.local/share}/autobot-api-brain`. Local Antigravity installs keep files co-located beside `server.py`.

## Tools (9 MCP Tools)
- `api_brain_run(task, model, workspace, attachment_paths, mode, service_tier, task_budget_usd, max_wall_sec, max_turns, max_output_tokens, disable_tools, concise, resume_task_id, conversation_id)`
- `api_brain_start(task, model, workspace, attachment_paths, mode, service_tier, task_budget_usd, max_wall_sec, max_turns, max_output_tokens, disable_tools, concise, resume_task_id, conversation_id)`
- `api_brain_poll(job_id, wait_sec)`
- `api_brain_cancel(job_id, cancel_all)`
- `api_brain_session_pin(conversation_id, model, mode, service_tier, clear)`
- `api_brain_turn_stats(conversation_id, api_task_id)`
- `api_brain_status(conversation_id)`
- `api_brain_set_budget(daily_limit_usd, bump_today_usd, flex_threshold_pct)`
- `api_brain_ping(model, service_tier, conversation_id)`
