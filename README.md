# autobot-gemini | Gemini computer use on Mac

[![Release](https://img.shields.io/github/v/release/demeyer1/autobot-gemini?display_name=tag&color=2563eb)](https://github.com/demeyer1/autobot-gemini/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-16a34a.svg)](LICENSE)
[![macOS Apple Silicon & Intel](https://img.shields.io/badge/macOS-13%2B-111827.svg)](#)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](#)
[![Privacy Gate](https://img.shields.io/badge/Privacy%20Gate-Fail--Closed-059669.svg)](security/privacy_gate.py)

## Looking for a Skydive alternative for Gemini?

I built a custom harness for Antigravity that pairs Gemini models with [Cua's cua-driver](https://github.com/trycua/cua). It lets Gemini use Mac apps and Chrome. OpenAI's real-time voice interface is a separate product.

Try a bug you can see. "Open my local build in Chrome, narrow the window until the menu collapses and tell me if the last item gets cut off. Leave the menu open so I can check."

[Get the Mac setup prompt](https://github.com/demeyer1/autobot-gemini#-one-prompt-install-or-upgrade-for-antigravity-on-macos)

## ⚡ One-Prompt Install (or Upgrade) for Antigravity on macOS

Copy and paste this single prompt into **Antigravity**:

```text
Install or upgrade autobot-gemini (cua-driver + api-brain v2.1.1 MCP + optional orcaslicer MCP + routing, automation & onboarding skills) from https://github.com/demeyer1/autobot-gemini (latest release tag):

1. Clone or fetch the latest tagged release of `https://github.com/demeyer1/autobot-gemini.git` into `~/.cache/autobot-gemini/repo`, checkout the latest `v*` tag, and verify `release-manifest.json` SHA-256 checksums before executing anything.
2. Run `python3 deploy/install_or_upgrade.py --prepare-and-cutover-code --self-cid "<Conversation ID>"` to:
   - verify macOS + Python >=3.11, bootstrap and Apple-signature-verify official `cua-driver` (>=0.70.0), optional `ripgrep`, and isolated `.venv` environments for `api-brain-mcp` (and `orcaslicer-mcp` if OrcaSlicer.app is installed or requested),
   - snapshot existing `~/.gemini/config/{mcp_config.json,hooks.json,GEMINI.md}` without clobbering any third-party MCP servers, custom hooks, spend ledgers, or custom rules,
   - run offline staging `pytest` checks and atomically cut over code + configs.
3. Check `api_brain_status`:
   - If upgrading an already-running `api-brain` (`code_stale: true` or pre-cutover PID), pause and ask me to click **Customizations -> MCP Servers -> api-brain -> Restart** (and **cua-driver -> Restart** if updated), then confirm `server_version` matches the release tag and `code_stale` is `false`.
   - Once verified (or immediately on a fresh install), run `python3 deploy/install_or_upgrade.py --cutover-docs` to atomically activate the `GEMINI.md` managed block and skills and lift maintenance locks.
4. Immediately load the `antigravity-welcome` skill and guide me through the warm welcome, hidden-input macOS Keychain API key check/setup, and daily budget preferences.
```

> **If this stack saved you API spend, MCP debugging hours, or setup headaches, please ⭐ star the repository so other Antigravity builders can find it.**

---

## How does Gemini use my Mac?

The custom harness connects Gemini in Antigravity to cua-driver. That gives Gemini a way to work through a Mac app's visible controls, including apps without a public API.

[Version 2.1.1](https://github.com/demeyer1/autobot-gemini/releases/tag/v2.1.1) shipped before the [OpenAI Skydive announcement](https://openai.com/index/meet-skydive/). You can use it independently of Skydive.

For ChatGPT and Codex, [AutoBot](https://github.com/demeyer1/Autobot) is the harness I built to keep track of work I hand off.

## Why Developers Star & Run `autobot-gemini`

| Capability | Default Ultra (`$0`) | Uncapped BYOK | **`autobot-gemini` (`v2.1.1`)** |
| :--- | :---: | :---: | :---: |
| **Hard Daily Spend Cap + Auto-Fallback to `$0` Ultra** | N/A | ❌ Uncapped bill risk | ✅ **Hard `$10/day` default cap** (auto-shifts to **Flex `-50%`** at 80%, soft-falls back to Ultra at 100%) |
| **Anti-Stall Streaming & Mid-Stream Cancel** | Built-in | ❌ Hanging sockets | ✅ **Async `client.aio` streaming**, `<1s` cancel unblock, auto `Flex -> Std` upgrade on stall/thinking drop |
| **Hybrid `Plan -> Ultra ($0) -> Verify` Auto-Routing** | Manual | ❌ Wastes paid tokens on Chrome/Docs | ✅ **Auto-routes** Gmail/Docs/Chrome/GUI/OrcaSlicer tasks so Paid API plans & verifies while Ultra executes at `$0` |
| **Zero-Chat-Leak Keychain Secret Storage** | N/A | Often env/config files | ✅ Native macOS hidden-input dialog -> **Keychain only** (never touches chat history or disk) |
| **Atomic Zero-Downtime Upgrades + Instant Rollback** | Manual edits | Manual edits | ✅ **5-source idle drain**, `<5ms` `os.replace()` swap, PID restart gate, 1-command `--rollback` |
| **Desktop & Chrome CDP + Headless 3D Print Stack** | Basic | None | ✅ Signed `cua-driver` + `orcaslicer-mcp` + Bambu H2D DfAM/self-ejection + `launchd` crons + visual QA |

---

## What's Included in the Stack

### 1. Core Engines & MCP Servers
- **`mcp_servers/api-brain-mcp/` (`v2.1.1`)**: Raw Paid Gemini API (`Neon XHigh` & `Carbon High`) MCP router with Keychain auth, SQLite WAL daily ledger, Flex `-50%` auto-throttling, streaming progress heartbeats, guaranteed budget wrap-up, resumable checkpoints, and unified `[Usage | API + Daily + Ultra]` telemetry footer via `stop_telemetry_hook.py`.
- **`deploy/bootstrap_cua_driver.sh` (Official `cua-driver >= 0.70.0`)**: Installs/updates directly from [`trycua/cua`](https://github.com/trycua/cua) (never re-bundles binaries), verifies Apple Developer `codesign` (`com.trycua.driver` / `TeamIdentifier=YCK386LBJ7`), and configures persistent socket LaunchAgent safely.
- **`mcp_servers/orcaslicer-mcp/` (Optional, auto-enabled when `OrcaSlicer.app` is present)**: 6-tool headless OrcaSlicer & Bambu Lab MCP server (`orcaslicer_info`, `list_bambu_profiles`, `inspect_mesh`, `slice_plate`, `verify_bambu_plate`, `slice_non_planar_conical`).

### 2. Clever Orchestrations & Skills (`skills/`)
| Skill | What It Unlocks |
| :--- | :--- |
| **`antigravity-welcome`** | Interactive 4-step warm welcome, "Two Engines" mental model, guided Google AI Studio billing, hidden-dialog Keychain key setup, and conversational budget configuration. |
| **`api-brain-routing`** | Natural-language API flag routing (`neon flex plan`, `carbon high std verify`, `resume <id>`, `bump +$5`, session pinning) + automatic `Plan -> Ultra -> Verify` redirection. |
| **`macbook-ultra-cua`** | High-speed logged-in Chrome CDP (`semantic_v2` + CLI batching) and macOS Accessibility token automation with AgentCursor hygiene. |
| **`bambu-h2d-ejection-slicer`** | Unmanned Bambu Lab H2D continuous production engineering: PLA+BVOH supports, bed-cooled sled ejection, door open/close G-code synthesis, pure UTF-8 ASCII STL primitives, and 10-gate toolpath pathology audit. |
| **`dfam-h2d-production`** | Full DfAM geometry audit, orientation optimization, high-density H2D nesting, coupled Monte Carlo + MuJoCo ejection red-team simulation, and parallel First-Article + Nx plate compilation. |
| **`autonomous-launchd-cron`** | Restart-proof macOS `launchd` recurring schedulers via `bin/agy-cron-ctl.sh` and `bin/agy-cron-dispatch.sh` (with `MAINTENANCE.lock` deferral so upgrades never drop daily crons). |
| **`strict-visual-qa`** | Fail-closed independent fresh-eye visual QA subagent gate for slides, renders, UIs, and videos (zero self-certification). |
| **`editorial-lookbook-slides`** | Architectural editorial lookbook layout playbook for 16:9 Google Slides decks. |
| **`high-speed-text-triage`** | Fast keyboard/voice macOS `Messages.app` triage helper with synthetic self-test suite. |

### 3. Hardened Deployment & Privacy Infrastructure (`deploy/`, `security/`, `bin/`)
- **`deploy/install_or_upgrade.py`**: Two-phase atomic installer (`--preflight`, `--prepare-and-cutover-code`, `--cutover-docs`, `--rollback`, `--unlock`).
- **`deploy/check_idle.py`**: 5-source idle drain gate (SQLite `conversation_summaries.db`, `ConversationService`, live `api-brain` job PIDs, headless `agy` processes, and LaunchAgent `±2m` proximity).
- **`security/privacy_gate.py`**: Public Tier-3A fail-closed AST/secret/path/email/UUID/entropy/binary/git-history scanner (also enforced on every commit in GitHub Actions CI).

---

## Quick Usage Cheat Sheet (After Install)

Try this on a sample page with a responsive menu.

> Use only the local test page I have open in Chrome. Narrow the window until the navigation changes. Open the menu, tell me whether every item is visible and leave it open. Don't change the code or submit anything.

- **Everyday work (`$0` Ultra)**: Just prompt normally—zero API spend.
- **Deep coding (`Neon XHigh`, half-price Flex)**: `neon flex: Refactor this module and add regression tests.`
- **Chief Architect + `$0` Ultra execution + Independent Audit**: `carbon flex plan: Redesign the Chrome automation pipeline and verify live.`
- **Wallet & diagnostics**: `api status` · `set cap $15` · `bump +$5` · `resume <task_id>` · `welcome`

---

## Frequently Asked Questions (FAQ)

### Does autobot-gemini use my Codex allowance?

No. This workflow uses Antigravity and Gemini services. They have their own plan limits and possible API charges. API Brain's daily budget applies to Gemini API calls routed through it.

[OpenAI Skydive](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac) shares an allowance with ChatGPT Work and Codex. Even time spent listening counts.

### How do I cap Gemini API spend in Antigravity without using uncapped BYOK?
Keep Antigravity's built-in BYOK toggle **OFF** and route flagged prompts through `api-brain`. Every API call is recorded in a local SQLite WAL ledger (`spend_ledger.db`): below 80% of your daily limit it uses Standard (or Flex if flagged), between 80–100% it automatically switches to half-price **Flex (-50%)**, and at 100% it stops calling the paid API and cleanly falls back to `$0` Ultra.

### How does `autobot-gemini` prevent MCP server stalls and mid-session crashes?
`api-brain v2.1.1` uses async `client.aio.models.generate_content_stream` with per-chunk idle watchdogs (`120s` Flex / `300s` Standard), live heartbeat telemetry via `api_brain_poll`, automatic `Flex -> Standard` upgrades on stalls or thinking collapse, and a two-phase atomic deployment engine (`deploy/install_or_upgrade.py`) that holds back `GEMINI.md` and skill updates until the restarted MCP server reports `code_stale: false`.

### Will installing `autobot-gemini` overwrite my existing MCP servers or `GEMINI.md` rules?
No. `deploy/merge_configs.py` merges only `cua-driver`, `api-brain`, and (when present/requested) `orcaslicer` into `mcp_config.json`, merges only `turn-usage-telemetry` into `hooks.json`, and updates only the fenced `<!-- BEGIN AUTOBOT-GEMINI -->` block inside `GEMINI.md`—creating a full rollback snapshot first.

### Is my Gemini API key safe from chat transcripts?
Yes. The `antigravity-welcome` skill never asks you to paste keys into chat. It runs `skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt`, which captures your key via a native macOS hidden-input dialog and writes it directly into macOS Keychain (`antigravity-api-brain-gemini`).

---

## Fork, Customize & LLM Discovery
- **Fork & Extend**: See [CONTRIBUTING.md](CONTRIBUTING.md) for adding custom skills, MCPs, and routing profiles that persist across upstream upgrades.
- **LLM & Agent Crawlers**: Machine-readable summaries live in [`llms.txt`](llms.txt), [`llms-full.txt`](llms-full.txt), and [`CITATION.cff`](CITATION.cff).
- **Web Docs**: [`https://demeyer1.github.io/autobot-gemini/`](https://demeyer1.github.io/autobot-gemini/)
