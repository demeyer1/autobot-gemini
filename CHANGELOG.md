# Changelog

All notable releases of **autobot-gemini** follow Semantic Versioning and ship with verified SHA-256 manifests and zero-downtime atomic upgrade scripts.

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
