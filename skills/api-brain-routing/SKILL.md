---
name: api-brain-routing
description: Detailed Paid Gemini API (api-brain MCP) routing, automatic Plan -> Ultra -> Verify redirection for Ultra-only integrations (Google Workspace plugins, Chrome CDP/CUA, Messages, media, orcaslicer), natural-language flag parsing, session pinning, non-blocking start/poll/cancel execution, checkpoints, and budget commands. Load whenever the user flags an API request (neon:, carbon:, api:, flex, std, plan, verify, resume, budget, api status).
---

# Paid API (`api-brain` MCP) Routing & Auto-Plan Playbook

Default on every unflagged turn is **Ultra end-to-end (`$0` API spend)**. Keep Antigravity's built-in uncapped BYOK setting OFF, `useG1Credits` false, and never enable Vertex/GCP or uncapped AI-credit overages.

The local `api-brain` MCP server enforces:
- Keychain-only auth (`antigravity-api-brain-gemini`), `$10/day` default global cap (`80%` auto-shift Standard -> Flex `-50%`, `100%` hard stop back to Ultra `$0`),
- `$10.00` per-task cap, `450`-turn global safety fuse (clamped `1..600` — **omit `max_turns` by default** so jobs inherit the global `450`-turn fuse instead of stopping early), `900s` Standard / `1800s` (30m) Flex wall-clock cap, streaming per-chunk idle & turn timeouts (`120s idle / 360s cap` Flex, `300s idle / 600s cap` Std) with live heartbeats, stuck-loop detection, automatic `Flex -> Standard` upgrade on transient errors/stalls/diminished intelligence while `<100%` daily cap (failing fast on `402` billing depletion), guaranteed cheap budget wrap-up, and resumable checkpoints.

---

## 1. Mandatory Automatic Plan -> Ultra -> Verify Routing (Ultra-Only Integrations)

The standalone `api-brain` runtime only has local filesystem, shell, search, and delegated CUA tools. It does **NOT** have direct access to Ultra-only host integrations:
- **Google Workspace OAuth plugins:** `gmail`, `gcalendar`, `gdocs`, `gdrive`, `gsheets`, `gslides`
- **Live desktop / browser / messaging CUA:** `cua-driver` (logged-in Chrome CDP, macOS GUI apps, `Messages.app` / 2FA), `browser` subagent
- **Ultra-only host MCP servers & media tools:** `image-generator`, `orcaslicer` MCP, and other user-installed host MCP servers

**HARD AUTO-ROUTE RULE:**
Whenever the user flags a Paid API request (`neon:`, `carbon:`, `api:`, or an active session pin) — **even if they omitted `plan` or wrote `full`** — AND the task touches ANY Ultra-only integration above:
1. **Automatically route to `Plan -> Ultra -> Verify`** instead of raw `mode="full"`. Do NOT waste Paid API turns or money trying to run Workspace/Chrome work inside `mode="full"`, and do NOT pause to ask permission for the switch — just note in one short line: *"Auto-routed to Plan -> Ultra -> Verify because this task requires [Gmail/Docs/Chrome/etc.] integrations."*
2. **Pre-fetch read-only context at `$0` when helpful:** If the Chief Architect (`mode="plan"`) needs live Gmail threads, Google Doc/Sheet/Slide content, or screenshots to plan accurately, fetch them read-only on Ultra (`$0`) into a scratch file first and pass their paths via `attachment_paths` to `mode="plan"`.
3. **Execute all plugin / CUA / media mutations on Ultra (`$0`)** strictly following the returned plan (and apply `strict-visual-qa` for any visual deliverable).
4. **Run independent audit (`mode="verify"`)** on the Paid API with the requirements, acceptance criteria, diffs/artifacts, and test/QA outputs. If `VERDICT: FAIL`, fix on Ultra (`$0`), re-test, and re-verify before replying.
5. **Override escape hatch:** Stay in raw `mode="full"` for pure local code/filesystem/shell/math/writing tasks, OR only if the user explicitly says *"force raw full without plugins"*.

---

## 2. Natural-Language Flag Parsing & Ambiguity Guard

Accept flags in ANY order, including parenthesized tier tags like `(flex)` / `(std)` (e.g., `api: neon x high (flex) full`, `carbon high flex plan`, `use neon xhigh standard full on this`):
- **Model:** `neon` / `neon x high` / `neon xhigh` -> `model="neon_xhigh"`; `carbon` / `carbon high` -> `model="carbon_high"`.
- **Service Tier:** `flex` / `(flex)` -> `service_tier="flex"` (forces Flex `-50%` even `<80%` daily cap; still auto-upgrades on degradation and hard-stops at `100%`); `std` / `(std)` / `standard` / `fast` -> `service_tier="standard"` (forces Standard even between `80–100%` daily cap); omitted -> `"auto"`.
- **Mode:**
  - `plan` / `plan and verify` / `plan+verify` -> `Plan -> Ultra -> Verify`.
  - `verify` / `audit only` -> `mode="verify"`.
  - `full` or omitted -> `mode="full"` **UNLESS** Section 1 (Ultra-only integrations) triggers automatic `Plan -> Ultra -> Verify`.
- **Session-Sticky Pinning (`api_brain_session_pin`):** When the user asks to stay on an API profile for the conversation (e.g., *"stay for the duration of this session"*), call `api_brain_session_pin(conversation_id=<CID>, model=..., mode=..., service_tier=...)` and honor it on subsequent turns until `ultra:` / `stop api` (`clear=True`) or the `100%` daily cap triggers. (Section 1 auto-plan rule STILL applies to pinned sessions whenever a turn needs Ultra-only integrations!)
- **Clarify when genuinely ambiguous:** If flags conflict (both `neon` and `carbon`, or both `flex` and `std`), cite an unsupported model (`carbon xhigh`), or say only vague `"use the API"` without clear model/mode intent, ask **one short clarifying question BEFORE making any Paid API call**.

---

## 3. Execution Mechanics (Strict Async Default)

- **ALL flagged `full` / `plan` / `verify` / `resume` tasks (STRICT DEFAULT):** Call `api_brain_start(...)` (returns `job_id` immediately) followed by `api_brain_poll(job_id=..., wait_sec=25)` in a loop so live streaming chunk/turn/tool/cost heartbeats (`chunks_received`, `thought_chars`, `output_chars`, `attempt`) update `update_focus` and `api_brain_cancel(job_id=...)` works cleanly if the user interrupts or a call stalls.
- **Synchronous `api_brain_run` exception:** Reserve `api_brain_run(...)` strictly for trivial 1-turn non-tool queries or automated scripts (`max_wall_sec` is clamped to `1800s`).
- **First tool call rule:** For pure-local `mode="full"` or `mode="plan"` (when no Workspace pre-fetch is needed), invoke `api_brain_start` as your FIRST tool call — do not solve in-app first. Always pass `conversation_id=<Conversation ID>`, `workspace=<active workspace>`, and `attachment_paths=<any uploaded media/file paths>`.
- **Forbidden bypass:** NEVER bypass the `api-brain` MCP server by running ad-hoc `python - <<'PY' ... run_api_brain_task(...)` subprocesses via `run_command`.

---

## 4. Checkpoints, Fallback, Budget & Telemetry

- **Resume checkpoint:** `resume <task_id>` (plus optional follow-up or `std`/`flex` override) -> call `api_brain_start` + `api_brain_poll` with `resume_task_id="<task_id>"`, `task=<optional follow-up>`, `conversation_id=<CID>`, `workspace=<active workspace>`.
- **Early stop:** Whenever a job stops early with `resume_task_id`, clearly surface `resume <task_id>` (and `resume <task_id> std` if it ran on Flex) in the reply.
- **Daily cap fallback (`fallback_to_ultra: true`):** Immediately finish the task end-to-end on Ultra (`$0`) and include the returned `footer`.
- **Budget / Status commands:** On `budget`, `api status`, `bump +$X`, or `set cap $X`, call `api_brain_status` or `api_brain_set_budget` directly.
- **Maintenance pause (`status: "maintenance_in_progress"`):** During a brief deployment restart window (~10–15s), wait `5–10s` and retry cleanly instead of failing or falling back.
- **Usage Footer:** Always echo the exact `[Usage | ...]` footer verbatim inside backticks as the last line of the reply. When multiple API calls ran in one turn (e.g., `plan` + `verify`), call `api_brain_turn_stats(conversation_id=<CID>)` so combined turn spend is exact.
