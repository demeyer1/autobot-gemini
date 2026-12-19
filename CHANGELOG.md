# Changelog

All notable releases of **autobot-gemini** follow Semantic Versioning and ship with verified SHA-256 manifests and zero-downtime atomic upgrade scripts.

## [2.4.0] - 2026-12-19 — "Full Stays Full" Native Workspace/MCP/Image Execution, Max-Intelligence Fidelity & Structured Checkpoint Replay

### Highlights
- **"Full Stays Full" (`mode="full"` Native Workspace CLIs, Local MCP Bridge & Paid Gemini Image API)**:
  - Abolished automatic `Plan -> Ultra -> Verify` demotion: flagged API requests (`neon:`, `carbon:`, `api:`, `full`, or pinned `full` sessions) now run end-to-end in `mode="full"` on the Paid API unless `plan` or `verify` is explicitly requested.
  - Added auto-provisioned, non-recursive `language_server plugin-cli` shims in `tools_local.py` (`_ensure_plugin_cli_shims()`) so authenticated Google Workspace CLIs (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar`) run natively first on `PATH` inside `mode="full"` `run_command` with zero Ultra LLM tokens.
  - Added `mcp_server_call` to invoke local stdio MCP servers (`orcaslicer`, etc. from `mcp_config.json`) directly from `mode="full"` (with recursive `api-brain` call protection and process-group cleanup).
  - Added `generate_image` (`gemini-3-pro-image` / `gemini-3.1-flash-image`) directly inside `mode="full"` with spend logged to `spend_ledger.db`, reserving `$0` Ultra strictly for pure interactive Chrome/macOS GUI computer-use steps via `delegate_cua_to_ultra` (upgraded to `gemini-4-neon-xhigh`).
- **Max-Intelligence Fidelity & Zero Nerfing**:
  - Enforced Strict Model Fidelity in `api-brain-routing/SKILL.md` and `GEMINI.managed-block.md`: always honors the exact requested model (`carbon_high` or `neon_xhigh`) with full `65536` output+thinking headroom by default, adds `disable_tools=True` for direct 1-turn blind audits/syntheses (replacing low `max_turns` workarounds), and adds `concise=True` (Concise Output Contract) when brevity is requested.
  - Added 1-shot `MAX_TOKENS` thinking-starvation auto-recovery (lifting lower caller-supplied `max_output_tokens` caps to `65536` on both main turns and wrap-ups) and fixed false-positive `flex_thinking_depth_drop` upgrades on routine tool turns.
  - Raised text-attachment capacity to `400,000` chars/file (`1,200,000` total) with explicit head (75%) + tail (25%) truncation banners, raised `MAX_TOOL_OUTPUT_CHARS` to `64,000`, and enforced `MIN_HTTP_TIMEOUT_SEC = 15.0` / `X-Server-Timeout >= 10` + `_wall_exhausted_for_retry()` guards.
- **Cache-Preserving Full-Depth Wrap-Ups & Structured Multi-Turn Checkpoint Replay**:
  - Primary early-stop wrap-ups now preserve `tools=mode_tools`, `tool_config=None`, and full `HIGH`/`XHIGH` thinking (`65536` max tokens, `32768` on budget stops; `210s` idle / `420s` server timeout) to retain ~95% implicit prompt cache hits, falling back once to `FunctionCallingConfigMode.NONE` only if the model emits tool calls with empty text.
  - Added structured multi-turn checkpoint replay on `resume_task_id` (with 1-shot digest fallback on HTTP 400), `write_file(..., append=True)` chunked file writes, post-thought idle-timeout steering, `<task_id>.segN.json` segment archiving, cumulative resume spend telemetry, and **63/63** passing offline `pytest` tests across macOS & Linux.

## [2.3.0] - 2026-12-18 — Standalone Cross-OS MCP Packaging, MCP Registry & Skydive/Opensky Comparison

### Highlights
- **Standalone Cross-OS `autobot-api-brain-mcp` Packaging (`macOS / Linux / Windows`)**:
  - Added `[project.scripts]` (`autobot-api-brain-mcp` & `api-brain-mcp`), Hatchling wheel build metadata, and CLI flags (`--version`, `--help`, offline keyless `--status`) in `mcp_servers/api-brain-mcp/server.py` and `pyproject.toml`.
  - Added `default_state_dir()` so standalone `uvx`/wheel installs store `spend_ledger.db`, `checkpoints/`, and `jobs/` cleanly under `${XDG_DATA_HOME:-~/.local/share}/autobot-api-brain` while preserving co-located paths for local Antigravity installs.
  - Synchronized `VERSION`, `SERVER_VERSION`, `pyproject.toml`, and `server.json` to `2.3.0`, enforced by offline `pytest` (`46/46`) and a new CI wheel build & CLI smoke-test step.
- **Official MCP Registry, GHCR OCI & Glama Metadata**:
  - Added `server.json` (`io.github.demeyer1/api-brain-mcp`), `glama.json`, multi-arch `mcp_servers/api-brain-mcp/Dockerfile`, and `.github/workflows/publish-mcp.yml` (GHCR OCI + OIDC Trusted Publishing for PyPI + Cosign-verified `mcp-publisher` `github-oidc`).
  - Added `<!-- mcp-name: io.github.demeyer1/api-brain-mcp -->` ownership marker and cross-client snippets (Claude Code, Gemini CLI, Cursor, Windsurf, Cline, Docker) to `mcp_servers/api-brain-mcp/README.md`.
- **Google AI Studio `AQ.` API Key Format Support (PR #1 — thanks `@pranavathreya`!)**:
  - Preserved & merged `AQ.` API key validation in `skills/antigravity-welcome/scripts/keychain_setup.py`, `skills/antigravity-welcome/SKILL.md`, and `GOOGLE_AUTH_KEY` detection in `security/privacy_gate.py`.
- **Walkthrough GIF & Comparison Docs (`docs/`)**:
  - Added `assets/demo-cdp-budget.gif` (17s illustrative split-screen walkthrough of `Plan -> $0 Chrome CDP semantic_v2 -> Verify` + `80%` Flex `-50%` ledger governor, `~400 KB`), plus `docs/opensky-vs-autobot-gemini.html` and `docs/gemini-budget-cap-mcp.html`.
  - Added a fair OpenAI Skydive vs. `saadkamal/opensky` vs. `autobot-gemini` comparison matrix, Codex-allowance FAQ, runtime privacy boundaries, and IndexNow verification file to GitHub Pages.

## [2.2.0] - 2026-12-10 — Architecture Diagrams, Hybrid Intelligence Economics & Flagship Launch Overhaul

### Highlights
- **Publication-Grade Visual Architecture & Economics Suite (`assets/` & `docs/assets/`)**:
  - Added high-DPI **`assets/architecture-diagram.png`** (`2400x1520`) mapping the complete end-to-end stack: Mobile Phone Remote Control -> Antigravity Host Orchestration Plane (`$0` Ultra default) -> Dual Engines (`api-brain` Frontier Gemini 4 MCP + Apple-signed `cua-driver` bare-metal macOS CUA) + Optional Modular Extensions rail.
  - Added high-DPI **`assets/hybrid-economics.png`** (`2400x1120`) visualizing how explicit flag-triggered hybrid routing (`Plan -> $0 Ultra Execute -> Verify`) plus automatic `Flex -50%` throttling at `80%` and `$0` Ultra fallback at `100%` unlocks **40%+ frontier intelligence** on hard tasks at a fraction of uncapped BYOK spend.
  - Upgraded **`assets/social-preview.png`** (`1280x640`) and `assets/social-preview.svg` for GitHub Social Preview & OpenGraph cards.
- **Flagship README, Landing Page & LLM Discovery Overhaul**:
  - Rewrote **`README.md`** around the three core superpowers — **40%+ Frontier Intelligence at Fractional Cost**, **Full Bare-Metal Desktop Computer Use**, and **Mobile Remote Control of Your MacBook Pro** — complete with real-world phone-to-Mac workflows, collapsible Mermaid architecture diagram, and clearer separation of optional extensions (`orcaslicer-mcp` & H2D DfAM).
  - Redesigned **`docs/index.html`** (GitHub Pages) into a responsive dark-mode editorial product page with embedded offline/online diagrams (`docs/assets/`), smooth navigation, interactive 1-prompt copy button, mobile zero-overflow layout, and updated JSON-LD + OpenGraph metadata.
  - Updated **`llms.txt`**, **`llms-full.txt`**, and **`CITATION.cff`** for `v2.2.0`.
- **Fail-Closed Privacy Gate Support for GitHub Pages Assets**:
  - Extended `security/privacy_gate.py` binary allowlist strictly to `.png` visual assets in `assets/` and `docs/assets/` (retaining the `1.5 MB` size cap and full fail-closed scanning).
  - Bundles hardened `api-brain` MCP runtime `v2.1.1` with zero runtime regressions.

## [2.1.1] - 2026-12-09 — 3x Global Turn Safety Fuse (450/600) & Billing Fail-Fast

- **3x Global Safety Turn Fuse**: Raised `DEFAULT_MAX_TURNS` from `150` to **`450`** and `MAX_TURNS_UPPER_BOUND` from `200` to **`600`** across `engine.py`, `server.py`, `README.md`, and `api-brain-routing/SKILL.md` so deep multi-turn builds finish cleanly while daily & per-task dollar caps still enforce hard spend limits.
- **`402` Prepayment Depletion Fail-Fast**: `_is_transient_api_error()` now immediately returns `False` on HTTP `402` / depleted prepayment credits so jobs fail fast and hand off cleanly to `$0` Ultra without wasting retries.
- **Byte-Identical Portable Core**: `tools_local.py` (`CUA_DRIVER_BIN` via `Path.home()`) and `ledger.py` (system local TZ + `API_BRAIN_TZ`) are now synchronized identically across live and public releases.

## [2.1.0] - 2026-12-09 — Anti-Stall Streaming API Brain, One-Prompt Installer & Full Orchestration Stack

### Why This Release Matters
Long-running AI agent sessions break in three painful ways: silent upstream socket stalls, runaway API bills, and brittle in-place config edits that crash active MCP servers. **`v2.1.0`** eliminates all three while packaging the complete macOS Antigravity power stack into a single copy-paste prompt.

### Highlights
- **Anti-Stall Streaming `api-brain` MCP (`v2.1.0`)**:
  - Async `client.aio.models.generate_content_stream` with watchdog cancellation (unblocks hung reads in `<1s`), live streaming heartbeats (`chunks_received`, `thought_chars`, `output_chars`, `attempt`), and integer `X-Server-Timeout` headers.
  - Automatic `Flex (-50%) -> Standard` upgrade on transient stalls or thinking-depth collapse while under the daily hard cap.
  - Guaranteed cheap tool-free wrap-up across all 4 stop gates (`task_budget_cap`, `daily_budget_cap`, `wall_timeout`, `max_turns`) with `+$0.50` daily wrap-up grace and resumable checkpoints.
  - Strict Keychain-only auth, SQLite WAL spend ledger, `code_stale` startup SHA-256 drift detection, and TTL-bounded `maintenance.lock` during upgrades.
- **Official Signed `cua-driver` (`>=0.70.0`) Bootstrap**:
  - Zero bundled binaries; installs/updates directly from `trycua/cua` with fail-closed Apple `codesign` (`com.trycua.driver` / `TeamIdentifier=YCK386LBJ7`) verification and safe default `standard` permission mode.
- **OrcaSlicer + Bambu Lab H2D Headless Manufacturing Orchestration**:
  - Full `orcaslicer-mcp` (6 headless tools including non-planar conical slicing), `bambu-h2d-ejection-slicer` (automated bed-cooled sled ejection & 10-gate G-code audit with pure UTF-8 ASCII STL primitives), and `dfam-h2d-production` (DfAM + parallel First-Article & Nx plate compilation).
- **Zero-Downtime Deployment, Autonomous Crons & Quality Gates**:
  - Portable two-phase atomic installer (`deploy/install_or_upgrade.py`) with 5-source idle drain check, non-destructive config merger, and instant `--rollback`.
  - Restart-proof macOS `launchd` cron orchestration (`autonomous-launchd-cron` + `bin/agy-cron-ctl.sh` / `agy-cron-dispatch.sh`), `strict-visual-qa`, `editorial-lookbook-slides`, `high-speed-text-triage`, and the interactive `antigravity-welcome` onboarding skill (with native macOS hidden-input Keychain setup—zero chat-log exposure).
- **Fail-Closed Privacy & Security Gate**:
  - Ships `security/privacy_gate.py` + GitHub Actions macOS CI verifying zero secrets, zero personal paths, and passing offline tests on every commit.
