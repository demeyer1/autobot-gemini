---
name: api-brain-routing
description: Detailed Paid Gemini API (api-brain MCP) routing, "Full Stays Full" end-to-end API execution (native Google Workspace CLIs, local MCP bridge, native Gemini image generation, and pure-CUA-only Ultra delegation), explicit Plan -> Ultra -> Verify mode, natural-language flag parsing, session pinning, non-blocking start/poll/cancel execution, checkpoints, and budget commands. Load whenever the user flags an API request (neon:, carbon:, api:, flex, std, plan, verify, resume, budget, api status).
---

# Paid API (`api-brain` MCP) Routing & "Full Stays Full" Playbook (`v2.4.0`)

Default on every unflagged turn is **Ultra end-to-end (`$0` API spend)**. Keep Antigravity's built-in uncapped BYOK setting OFF, `useG1Credits` false, and never enable Vertex/GCP or uncapped AI-credit overages.

The local `api-brain` MCP server enforces:
- Keychain-only auth on macOS (`antigravity-api-brain-gemini`) or `GEMINI_API_KEY` on Linux/Windows/Docker, `$10/day` default global cap (`80%` auto-shift Standard -> Flex `-50%`, `100%` hard stop back to Ultra `$0`),
- `$10.00` per-task cap, `450`-turn global safety fuse (clamped `1..600` — **omit `max_turns` by default** so jobs inherit the global `450`-turn fuse instead of tripping early `safety_turn_fuse`), `900s` Standard / `1800s` (30m) Flex wall-clock cap, streaming per-chunk idle & turn timeouts (`120s idle / 360s cap` Flex, `300s idle / 600s cap` Std; `>=15s` floor & `X-Server-Timeout >=10s`), live heartbeats, stuck-loop detection, automatic `Flex -> Standard` upgrade on transient errors/stalls/true intelligence collapse (without false-triggering on routine tool turns), full-depth cache-preserving wrap-ups (`32768`/`65536` tokens, `210s`/`420s` timeouts, `tool_config=None`), 1-shot `MAX_TOKENS` thinking-starvation auto-recovery to `65536`, optional `max_output_tokens` (`1..65536`), `disable_tools=True`, `concise=True`, and structured multi-turn checkpoint replay.

---

## 1. "Full Stays Full" Rule (API for Everything Beyond Pure Computer Use)

In `api-brain-mcp` `v2.4.0`, `mode="full"` has native access to:
- **Local code, filesystem, search & shell:** `read_file`, `write_file` (with `append=True` chunked writes), `edit_file`, `list_dir`, `search_files`, `run_command`
- **Authenticated Google Workspace CLIs inside `run_command`:** `gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar` (via auto-provisioned non-recursive `language_server plugin-cli` shims; pass `AGY_ACCOUNT=<account-name>` when multiple Workspace accounts are connected)
- **Local stdio MCP servers:** `mcp_server_call` (e.g., `server="orcaslicer"` directly against `~/.gemini/config/mcp_config.json`)
- **Paid Gemini API Image Generation & Editing:** `generate_image` (`gemini-3-pro-image` / `gemini-3.1-flash-image`, logged directly to `spend_ledger.db`)
- **Pure Computer-Use (CUA) delegation:** `cua_driver_call` (0-token direct socket reads/actions) and `delegate_cua_to_ultra` (`$0` Ultra delegation via `gemini-4-neon-xhigh` strictly for interactive Chrome browser / macOS GUI / `Messages.app` UI steps)

**HARD FULL-STAYS-FULL RULE:**
1. Whenever the user flags a Paid API request (`neon:`, `carbon:`, `api:`, `full`, or an active `mode="full"` session pin) **without explicitly asking for `plan` or `verify`**, **ALWAYS dispatch and complete the work in `mode="full"` on the Paid API**.
2. **NEVER demote a `full` (or default API) request to `Plan -> Ultra -> Verify`** just because it touches Google Slides, Google Drive, Docs, Sheets, Gmail, Calendar, OrcaSlicer, images, or CUA. Let `mode="full"` own 100% of the thinking, architecture, code/payload writing, Workspace CLI calls, local MCP calls, and image generation, using Ultra **strictly** for pure interactive CUA subtasks via `delegate_cua_to_ultra` (plus an independent `strict-visual-qa` fresh-eye subagent check after `mode="full"` exports visual deliverables when required by `strict-visual-qa`).
3. **Explicit `Plan -> Ultra -> Verify` (`mode="plan"` -> Ultra -> `mode="verify"`)**: Use this 3-stage budget-stretching split **ONLY when the user explicitly writes `plan`** (e.g., `carbon plan:`, `neon flex plan:`, `plan and verify`, or an active `mode="plan"` session pin).

---

## 2. Natural-Language Flag Parsing & Ambiguity Guard

Accept flags in ANY order, including parenthesized tier tags like `(flex)` / `(std)` (e.g., `api: neon x high (flex) full`, `carbon high flex plan`, `use neon xhigh standard full on this`):
- **Model:** `neon` / `neon x high` / `neon xhigh` -> `model="neon_xhigh"`; `carbon` / `carbon high` -> `model="carbon_high"`.
- **Service Tier:** `flex` / `(flex)` -> `service_tier="flex"` (forces Flex `-50%` even `<80%` daily cap; still auto-upgrades on degradation and hard-stops at `100%`); `std` / `(std)` / `standard` / `fast` -> `service_tier="standard"` (forces Standard even between `80–100%` daily cap); omitted -> `"auto"`.
- **Mode:**
  - `full` or omitted -> `mode="full"` end-to-end on the Paid API (**Full Stays Full** — never demote to `plan`).
  - `plan` / `plan and verify` / `plan+verify` -> `Plan -> Ultra ($0) -> Verify` (used ONLY when explicitly requested).
  - `verify` / `audit only` -> `mode="verify"` (read-only independent `VERDICT: PASS/FAIL` audit).
- **Session-Sticky Pinning (`api_brain_session_pin`):** When the user asks to stay on an API profile for the conversation (e.g., *"stay on carbon high std full for this session"*), call `api_brain_session_pin(conversation_id=<CID>, model=..., mode=..., service_tier=...)` and honor it on subsequent turns until `ultra:` / `stop api` (`clear=True`) or the `100%` daily cap triggers.
- **Clarify when genuinely ambiguous:** If flags conflict (both `neon` and `carbon`, or both `flex` and `std`), cite an unsupported model (`carbon xhigh`), or say only vague `"use the API"` without clear model/mode intent, ask **one short clarifying question BEFORE making any Paid API call**.

---

## 3. Execution Mechanics (Strict Async Default)

- **ALL flagged `full` / `plan` / `verify` / `resume` tasks (STRICT DEFAULT):** Call `api_brain_start(...)` (returns `job_id` immediately) followed by `api_brain_poll(job_id=..., wait_sec=25)` in a loop so live streaming chunk/turn/tool/cost heartbeats (`chunks_received`, `thought_chars`, `output_chars`, `attempt`) update `update_focus` and `api_brain_cancel(job_id=...)` works cleanly if the user interrupts or a call stalls.
- **Synchronous `api_brain_run` exception:** Reserve `api_brain_run(...)` strictly for trivial 1-turn non-tool queries or automated scripts (`max_wall_sec` is clamped to `1800s`).
- **First tool call rule:** Invoke `api_brain_start` as your FIRST tool call — do not solve in-app first. Always pass `conversation_id=<Conversation ID>`, `workspace=<active workspace>`, and `attachment_paths=<any uploaded media/file paths>`.
- **Forbidden bypass:** NEVER bypass the `api-brain` MCP server by running ad-hoc `python - <<'PY' ... run_api_brain_task(...)` subprocesses via `run_command`.

---

## 3B. Strict Model & Intelligence Fidelity + Prompt Hygiene (`v2.4.0`)

Deliver full requested intelligence without silent downgrades, output starvation, or prompt bloat:
1. **Strict Model Fidelity:**
   - **Always honor the exact model requested** (`carbon_high` or `neon_xhigh`) — NEVER silently substitute or downgrade.
   - Only when the user leaves the model choice open: pick `neon_xhigh` for concise prose, summaries, tight architectural plans, and rapid multi-file builds; pick `carbon_high` for high-recall visual defect hunting, adversarial blind audits, or flagship deep reasoning.
2. **Use Direct Controls (Zero Nerfing):**
   - Pass **`disable_tools=True`** for single-turn attached-image blind audits, summaries, and prompt syntheses (never pass `max_turns=1..4` to force 1-turn behavior; omit `max_turns` on multi-turn work).
   - Leave **`max_output_tokens` unset** (defaults to `65536` full headroom) unless the user explicitly asks to cap output; `api-brain` auto-recovers once to `65536` if a lower cap starves thinking into `MAX_TOKENS`.
   - Pass **`concise=True`** ONLY when the user asks for brevity (`concise`, `executive summary`, sentence/word cap) — include explicit word/sentence ceilings when requested.
   - **Flex vs Standard nuance:** Flex (`-50%`) keeps the exact same model and `thinking_level` (`HIGH`/`XHIGH`), and auto-upgrades to Standard on queue stalls (`TTFC >= 75s`), transient errors, or thinking collapse; however, long 20+ turn loops hold ~90–95% implicit prompt cache hits more reliably on Standard (`std`) than on Flex queues.
3. **Orchestrator Prompt Proportionality & Zero Baiting:**
   - Keep dispatched prompts crisp and proportional (**never inflate a short user prompt by >3x** with redundant checklists or contradictory mandates).
   - Never bait `carbon_high` to reject a verified concise draft or stuff 15+ demands into a tiny sentence cap.
4. **Targeted Brevity Compliance Gate:**
   - Preserve full substantive depth by default. Only trim or tighten API output on Ultra when the user explicitly specified a word/sentence limit and the model exceeded it.

---

## 4. Checkpoints, Fallback, Budget & Telemetry

- **Resume checkpoint:** `resume <task_id>` (plus optional follow-up or `std`/`flex` override) -> call `api_brain_start` + `api_brain_poll` with `resume_task_id="<task_id>"`, `task=<optional follow-up>`, `conversation_id=<CID>`, `workspace=<active workspace>`. Replays structured multi-turn conversation history verbatim (with automatic 1-shot digest fallback on HTTP 400).
- **Early stop:** Whenever a job stops early with `resume_task_id`, clearly surface `resume <task_id>` (and `resume <task_id> std` if it ran on Flex) in the reply.
- **Daily cap fallback (`fallback_to_ultra: true`):** Immediately finish the task end-to-end on Ultra (`$0`) and include the returned `footer`.
- **Budget / Status commands:** On `budget`, `api status`, `bump +$X`, or `set cap $X`, call `api_brain_status` or `api_brain_set_budget` directly.
- **Maintenance pause (`status: "maintenance_in_progress"`):** During a brief deployment restart window (~10–15s), wait `5–10s` and retry cleanly instead of failing or falling back.
- **Usage Footer:** Always echo the exact `[Usage | ...]` footer verbatim inside backticks as the last line of the reply. When multiple API calls ran in one turn (e.g., `plan` + `verify`), call `api_brain_turn_stats(conversation_id=<CID>)` so combined turn spend is exact.
