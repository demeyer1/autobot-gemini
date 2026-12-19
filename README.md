<div align="center">

# autobot-gemini

### Budget-Capped Gemini 4 MCP Router + Bare-Metal macOS Desktop & Chrome CUA — A Developer-Grade Skydive Alternative

[![Release](https://img.shields.io/github/v/release/demeyer1/autobot-gemini?display_name=tag&color=7c3aed)](https://github.com/demeyer1/autobot-gemini/releases)
[![Docs](https://img.shields.io/badge/Docs-GitHub%20Pages-0284c7.svg)](https://demeyer1.github.io/autobot-gemini/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)
[![MCP: macOS / Linux / Windows](https://img.shields.io/badge/MCP-macOS%20%7C%20Linux%20%7C%20Windows-111827.svg)](#option-1--standalone-api-brain-mcp-any-mcp-client--macos--linux--windows)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](mcp_servers/api-brain-mcp/pyproject.toml)
[![Privacy Gate](https://img.shields.io/badge/Privacy%20Gate-Fail--Closed-059669.svg)](security/privacy_gate.py)

**Looking for a Skydive alternative for Gemini?** `autobot-gemini` pairs a hard-capped **Gemini 4 Neon XHigh & Carbon High MCP router** (`$10/day` default cap, `80%` Flex `-50%` auto-throttle, resumable async checkpoints) with official Apple-notarized **[Cua's `cua-driver`](https://github.com/trycua/cua)** for deterministic **logged-in Chrome CDP (`semantic_v2`) & native macOS app control** — controlled locally or remotely from your phone. *(For ChatGPT and Codex, see [AutoBot](https://github.com/demeyer1/Autobot).)*

[⚡&nbsp;Install](#-quick-start-standalone-mcp-or-full-macos-stack) · [⚖️&nbsp;vs.&nbsp;Skydive&nbsp;&amp;&nbsp;Opensky](#%EF%B8%8F-autobot-gemini-vs-openai-skydive-vs-opensky) · [🧠&nbsp;40%+&nbsp;Economics](#-how-you-get-40-or-more-intelligence-at-a-fraction-of-the-cost) · [📲&nbsp;Phone&nbsp;CUA](#-full-bare-metal-desktop-computer-use--controlled-from-your-phone) · [🚀&nbsp;Workflows](#-real-world-workflows-you-can-run-from-your-phone-today) · [🌐&nbsp;Web&nbsp;Docs](https://demeyer1.github.io/autobot-gemini/)

</div>

<p align="center">
  <img src="assets/demo-cdp-budget.gif" alt="Illustrative workflow walkthrough of autobot-gemini v2.4.0: capped Gemini 4 Neon/Carbon routing + $0 Chrome CDP semantic_v2 CUA under a $10/day SQLite WAL budget cap with 80% Flex -50% auto-throttling" width="100%" />
</p>

---

<table>
<tr>
<td width="33%" valign="top">

### 🧠 40%+ Frontier Intelligence
Route only the hardest planning, deep refactoring, and independent `PASS/FAIL` audits to raw **Gemini 4 Neon XHigh** & **Carbon High**. Offload ~80% of routine execution to **`$0` Ultra**, enforced by a hard SQLite daily cap (`$10/day` default) and automatic **Flex `-50%`** throttling.

</td>
<td width="33%" valign="top">

### 💻 Bare-Metal Desktop CUA
Drive your **real logged-in Chrome browser** via CDP (`semantic_v2`) and **any native macOS app** via Accessibility (`AX` tokens) using official Apple-signed **`cua-driver`** (`>=0.70.0`). No fragile logged-out headless sandboxes or re-bundled binaries.

</td>
<td width="33%" valign="top">

### 📲 Remote Phone Control
Trigger voice or chat prompts from **Antigravity Mobile** anywhere in the world. Your Mac executes real browser, desktop, `Messages.app`, Google Workspace, and git workflows autonomously — and reports back with verified results and a 1-line spend receipt.

</td>
</tr>
</table>

<p align="center">
  <img src="assets/architecture-diagram.png" alt="autobot-gemini End-to-End Architecture: Mobile Remote Control, Antigravity Orchestration Plane, Budget-Capped Gemini 4 api-brain MCP, and Apple-Signed cua-driver Bare-Metal Desktop CUA" width="100%" />
</p>

---

## ⚡ Quick Start: Standalone MCP or Full macOS Stack

### Option 1 — Standalone `api-brain-mcp` (Any MCP Client · macOS / Linux / Windows)
Use the **hard-capped Gemini 4 router** (`$10/day` SQLite WAL cap, `80%` Flex `-50%` auto-throttle, async `start`/`poll`/`cancel`, `resume_task_id` checkpoints) directly in **Claude Code, Gemini CLI, Cursor, Windsurf, Cline, or Goose** — no Antigravity required:

```bash
# Try it offline with no API key ($0 — prints local ledger & server status JSON)
uvx --from "git+https://github.com/demeyer1/autobot-gemini.git#subdirectory=mcp_servers/api-brain-mcp" \
  autobot-api-brain-mcp --status

# Or add straight to Claude Code (supports AQ. and AIza... Google AI Studio keys)
claude mcp add api-brain -e GEMINI_API_KEY="$GEMINI_API_KEY" -- \
  uvx --from "git+https://github.com/demeyer1/autobot-gemini.git#subdirectory=mcp_servers/api-brain-mcp" \
  autobot-api-brain-mcp

# Or build & run in Docker directly from the tagged release
docker build -t autobot-api-brain-mcp "https://github.com/demeyer1/autobot-gemini.git#v2.4.0:mcp_servers/api-brain-mcp"
docker run -i --rm -e GEMINI_API_KEY="$GEMINI_API_KEY" \
  -v autobot-api-brain-data:/data autobot-api-brain-mcp
```

See the full cross-client JSON snippet guide in [`docs/gemini-budget-cap-mcp.html`](https://demeyer1.github.io/autobot-gemini/gemini-budget-cap-mcp.html) and [`mcp_servers/api-brain-mcp/README.md`](mcp_servers/api-brain-mcp/README.md).

### Option 2 — One-Prompt Full Stack Install (or Upgrade) for Antigravity on macOS

Copy and paste this single prompt into **Antigravity** (from your Mac or remotely from your phone):

```text
Install or upgrade autobot-gemini (signed cua-driver + budget-capped api-brain MCP + optional orcaslicer MCP + routing, CUA, cron & onboarding skills) from https://github.com/demeyer1/autobot-gemini (latest release tag):

1. Clone or fetch the latest tagged release of `https://github.com/demeyer1/autobot-gemini.git` into `~/.cache/autobot-gemini/repo`, checkout the latest `v*` tag, and verify `release-manifest.json` SHA-256 checksums before executing anything.
2. Run `python3 deploy/install_or_upgrade.py --prepare-and-cutover-code --self-cid "<Conversation ID>"` to:
   - verify macOS + Python >=3.11, bootstrap and Apple-signature-verify official `cua-driver` (>=0.70.0), optional `ripgrep`, and isolated `.venv` environments for `api-brain-mcp` (and `orcaslicer-mcp` if OrcaSlicer.app is installed or requested),
   - snapshot existing `~/.gemini/config/{mcp_config.json,hooks.json,GEMINI.md}` without clobbering any third-party MCP servers, custom hooks, spend ledgers, or custom rules,
   - run offline staging `pytest` checks and atomically cut over code + configs.
3. Check `api_brain_status` (or on a brand-new fresh install before MCP servers are loaded in-session, run `~/.gemini/config/mcp_servers/api-brain-mcp/.venv/bin/python ~/.gemini/config/mcp_servers/api-brain-mcp/server.py --status`):
   - If upgrading an already-running `api-brain` (`code_stale: true` or pre-cutover PID), pause and ask me to click **Customizations -> MCP Servers -> api-brain -> Restart** (and **cua-driver -> Restart** if updated), then confirm `code_stale` is `false`.
   - On a fresh install, run `python3 deploy/install_or_upgrade.py --cutover-docs` immediately to activate the `GEMINI.md` managed block and skills and lift maintenance locks, then remind me to refresh/restart `api-brain` and `cua-driver` in **Customizations -> MCP Servers** so the new MCP tools attach to active chats.
   - On an upgrade once the restart is verified, run `python3 deploy/install_or_upgrade.py --cutover-docs`.
4. Immediately load the `antigravity-welcome` skill and guide me through the warm welcome, hidden-input macOS Keychain API key check/setup, and daily budget preferences.
```

> **Non-destructive by design:** Your existing MCP servers, custom `GEMINI.md` rules, hooks, and spend history are never overwritten — every install snapshots a 1-command `--rollback` backup first.
>
> **If `autobot-gemini` gave your agents frontier intelligence, real desktop control, or saved you API spend, please ⭐ star the repository so other builders can discover it.**

---

## ⚖️ `autobot-gemini` vs. OpenAI Skydive vs. `opensky`

[`v2.1.1`](https://github.com/demeyer1/autobot-gemini/releases/tag/v2.1.1) shipped before the [OpenAI Skydive announcement](https://openai.com/index/meet-skydive/). All three tools target different layers of desktop AI — pick the right one for your workflow *(full breakdown: [Skydive vs. Opensky vs. autobot-gemini](https://demeyer1.github.io/autobot-gemini/opensky-vs-autobot-gemini.html))*:

| Capability | **OpenAI Skydive** | **[`saadkamal/opensky`](https://github.com/saadkamal/opensky)** (`v0.8.0`) | **`autobot-gemini` (`v2.4.0`)** |
| :--- | :--- | :--- | :--- |
| **Best For** | Native real-time voice desktop companion in ChatGPT | Cross-platform voice/text desktop assistant + offline Ollama | **Autonomous coding + Chrome CDP + budget-capped Gemini routing** |
| **OS Support** | macOS *(at launch)* | **macOS, Windows, Linux** (GNOME, KDE, Hyprland, Wayland/X11) | `api-brain-mcp`: **macOS / Linux / Windows** · Full `cua-driver` CUA: **macOS 13+** |
| **Real-Time Voice Streaming** | ✅ Built-in | ✅ WebSocket audio + local Whisper | ❌ Text / MCP / Antigravity Mobile voice notes |
| **Offline Local Models** | ❌ Cloud only | ✅ **Ollama + Whisper** | ❌ Cloud Gemini API (plus `$0` Antigravity Ultra) |
| **Browser Automation** | Cloud vision | Screenshots + OS AX tree + Tesseract WASM OCR | ✅ **Chrome DevTools Protocol (CDP)** `semantic_v2` DOM via upstream `cua-driver` *(optional 0 screenshots)* |
| **Codebase / File / Shell Tools** | Separate Codex app | ❌ UI commands only | ✅ Built-in `read`/`write`/`edit`/`ripgrep`/`run_command` closed loop |
| **Hard API Spend Cap & Throttle** | Shares ChatGPT/Codex allowance | ❌ No billing ledger or `$` cutoff | ✅ **SQLite WAL cap (`$10/day` default), `80%` Flex `-50%`, `100%` hard stop** |
| **Async Jobs & Checkpoints** | Interactive session | Ephemeral live session | ✅ **`start`/`poll`/`cancel`, `resume_task_id`, `120s`/`300s` watchdogs, `launchd` crons** |
| **Standalone Install** | OpenAI desktop app | Signed `.dmg` / `.exe` / `.AppImage` + keyless *"Skip"* mode | `uvx` / Docker (any MCP client) · 1-prompt full macOS Antigravity stack |

---

## 🧠 How You Get 40% or More Intelligence at a Fraction of the Cost

Most AI power users get stuck in a frustrating tradeoff:
- **Standard subscription chat (`$0` extra API)** handles everyday work well, but hits a reasoning ceiling on complex multi-file architecture, race-condition debugging, and adversarial code/security audits.
- **Uncapped BYOK (`100%` paid API)** removes that ceiling — then silently burns expensive frontier tokens on every routine Chrome click, file read, lint fix, and Google Doc update, creating surprise `$50–$200+` afternoons and hanging sessions on socket stalls.

**`autobot-gemini` eliminates the tradeoff with Hybrid Brain Routing (`api-brain` MCP).**

<p align="center">
  <img src="assets/hybrid-economics.png" alt="Hybrid Intelligence Economics comparing Subscription Only, Uncapped BYOK, and autobot-gemini Hybrid Brain with Plan -> $0 Ultra Execute -> Verify and Flex -50% auto-throttling" width="100%" />
</p>

### Why Hybrid Routing Beats Uncapped BYOK

1. **Zero Accidental Spend (`$0` Default):** Keep Antigravity's built-in uncapped BYOK toggle **OFF**. Every normal unflagged turn stays on `$0` Ultra. You only engage raw Paid Gemini 4 API when you explicitly prefix a hard task with `neon:` (**Gemini 4 Neon XHigh**, `thinking_level=xhigh`) or `carbon:` (**Gemini 4 Carbon High**, `thinking_level=high`) — or pin a session intentionally.
2. **"Full Stays Full" by Default (`mode="full"`), Plus Explicit `Plan -> $0 Ultra -> Verify` When You Want Budget Stretching:**
   - **"Full Stays Full" (`neon:` / `carbon:` default in `v2.4.0`):** Flagged prompts never get silently downgraded. `mode="full"` owns 100% of thinking, architecture, code/payload writing, authenticated **Google Workspace CLIs** (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar` via non-recursive `language_server plugin-cli` shims), **local MCP servers** (`mcp_server_call`, e.g., `orcaslicer`), and **Paid Gemini Image generation** (`generate_image`), delegating *only* pure interactive Chrome/macOS GUI computer-use subtasks to **`$0` Ultra** (`delegate_cua_to_ultra`).
   - **Explicit `Plan -> $0 Ultra Execute -> Verify` (`neon plan:` / `carbon flex plan:`):** Whenever you *choose* to stretch a small daily budget, add `plan`:
     - **Stage 1 — Chief Architect (`mode="plan"`, Read-Only API):** Gemini 4 Neon XHigh or Carbon High inspects the codebase and produces an exact numbered Execution Plan + Acceptance Criteria.
     - **Stage 2 — Heavy Execution (`$0` Ultra + Signed `cua-driver`):** Antigravity executes boilerplate edits and GUI steps at **`$0` extra API cost**.
     - **Stage 3 — Independent Verifier (`mode="verify"`, Read-Only API):** Frontier Gemini runs diffs/tests and returns an unvarnished `VERDICT: PASS` or `VERDICT: FAIL`.
3. **Hard SQLite Wallet Governor + Automatic `Flex -50%` Shifting:** Every call is tracked in a local SQLite WAL ledger (`spend_ledger.db`, `0600` perms):
   - **`0–80%` of daily cap (`$10/day` default):** Runs Priority Standard — or force half-price **`flex` (`-50%`)** anytime (`neon flex:`, `carbon flex plan:`).
   - **`80–100%` of daily cap:** Automatically shifts remaining calls to half-price **Flex `-50%`**, stretching your daily budget up to 2× further.
   - **`100%` of daily cap (or HTTP `402` billing depletion):** Fails fast with zero retry waste and **cleanly hands off to `$0` Ultra** — long tasks never crash mid-flight.
4. **Anti-Stall Streaming, 95% Cache Wrap-Ups & Resumable Checkpoints:**
   - Async `client.aio.models.generate_content_stream` with bounded per-chunk idle watchdogs (`120s` Flex / `300s` Standard), `<1s` cooperative cancellation, and live `api_brain_poll` chunk/thought/cost heartbeats.
   - Automatically upgrades `Flex -> Standard` on queue stalls, transient `429`/`503` blips, or thinking-depth drops while under cap.
   - Early stops preserve byte-identical tool declarations so Gemini 4's **95% implicit prompt cache** hits on the wrap-up turn, and write `0600` checkpoints resumable with `resume <task_id>`.

### Side-by-Side Comparison

| Capability | Standard Ultra (`$0`) | Uncapped BYOK | **`autobot-gemini` (`v2.4.0`)** |
| :--- | :---: | :---: | :---: |
| **Frontier Reasoning Ceiling (`Neon XHigh` / `Carbon High`)** | Baseline | ✅ Frontier | ✅ **Full-fidelity `Full` / `Plan` / `Verify` (zero silent downgrades)** |
| **Hard Daily Spend Cap + Auto-Fallback to `$0` Ultra** | N/A | ❌ Uncapped bill risk | ✅ **Hard `$10/day` default cap** (`80%` → **Flex `-50%`**, `100%` → `$0` Ultra) |
| **Pure-CUA `$0` Delegation + Optional `Plan` Mode** | Built-in | ❌ Burns paid tokens on every click | ✅ **Pure GUI CUA runs on `$0` Ultra; Workspace/MCP/Code stay on API** |
| **Anti-Stall Streaming & Mid-Stream Cancel** | Built-in | ❌ Hanging sockets | ✅ **Async `client.aio` watchdogs**, `<1s` cancel, auto `Flex → Std` upgrade |
| **Full Bare-Metal macOS Desktop + Logged-In Chrome CUA** | Basic | None | ✅ **Apple-signed `cua-driver` (`>=0.70.0`)** — real Chrome CDP + macOS AX |
| **Remote Control From Your Mobile Phone** | Chat only | Chat only | ✅ **Full remote Mac desktop + cron execution** with exact `[Usage]` receipts |
| **Zero-Chat-Leak Secret Storage** | N/A | Often `.env` / configs | ✅ **Native macOS hidden-input dialog → Keychain only** (`0` chat-log exposure) |
| **Zero-Downtime Atomic Upgrades + Instant Rollback** | Manual | Manual | ✅ **5-source idle drain**, `<5ms` `os.replace()`, 1-command `--rollback` |

---

## 📲 Full Bare-Metal Desktop Computer Use — Controlled From Your Phone

Cloud sandboxes and headless Playwright scripts break the moment real work begins: expired SSO sessions, corporate cookies, native macOS apps, `Messages.app` 2FA codes, Figma/Slack/Linear tabs, or local dev servers.

**`autobot-gemini` turns your actual logged-in MacBook Pro into an agent-ready workstation you can pilot remotely from your phone:**

- **Official Apple-Signed `cua-driver` (`>=0.70.0`):** Installed directly from upstream [`trycua/cua`](https://github.com/trycua/cua) (never re-bundled) and fail-closed verified against Apple Developer `codesign` (`com.trycua.driver` / `TeamIdentifier=YCK386LBJ7`).
- **Real Logged-In Chrome via CDP (`semantic_v2`):** Attaches to your `existing_profile` with typed DOM `refs`, runs batched multi-step browser flows in `~1–2s` via CLI without constantly stealing focus, handles saved Chrome autofill sign-ins cleanly (zero raw password extraction), and avoids bot-flagged headless shells.
- **Native macOS Apps via Accessibility (`AX`):** Drives native macOS windows, dialogs, and menus using exact `element_token` snapshots (`include_screenshot: false` on routine refreshes) and batched `run_steps` / `run_script` actions with AgentCursor hygiene.
- **High-Speed `Messages.app` Triage & Voice Control:** Scan unread `iMessage` / `SMS` / `RCS` threads without prematurely clearing unread badges, draft natural replies with strict pre-send target verification (`triage_messages.py`), or handle 2FA workflows remotely.
- **Mobile Phone Remote Command Center + Restart-Proof Crons:** Open **Antigravity Mobile** from anywhere — send a voice note or text prompt to kick off a `carbon flex plan:` code build, a live Chrome research & CRM update, a `Messages.app` triage session, or a standing macOS `launchd` cron (`agy-cron-ctl.sh`) that survives server restarts and Mac reboots. Every turn finishes with an exact 1-line `[Usage | API + Daily + Ultra]` telemetry receipt.

---

## 🚀 Real-World Workflows You Can Run From Your Phone Today

| What You Say / Type From Your Phone | How `autobot-gemini` Orchestrates It | What Lands Back on Your Phone |
| :--- | :--- | :--- |
| **`carbon flex plan:`** *"Audit our auth middleware for race conditions, patch it, run pytest, and open a draft PR in Chrome."* | **Carbon High (Flex `-50%`)** reads the repo & writes the exact fix spec → **`$0` Ultra** edits files, runs `pytest`, and drives your logged-in Chrome via `cua-driver` CDP to open the draft PR → **Carbon High** audits `git diff` + test output. | Verified PR URL, full diff audit (`VERDICT: PASS`), and receipt: ``[Usage | API $0.19 (Flex -50%) • Day $1.12/$10.00]`` |
| **`neon flex:`** *"Refactor `billing/ledger.py` to support multi-currency rounding and add 15 edge-case tests."* | **Neon XHigh (Flex `-50%`)** runs directly in `mode="full"` with local file/shell tools, async streaming heartbeats, and a 450-turn safety fuse — auto-upgrading to `Standard` only if Flex stalls. | Passing test suite, clean diff, zero hanging sockets, and exact spend receipt. |
| ***(No prefix — `$0` Ultra)*** *"Triage my unread texts in Messages and draft replies for anything urgent from the team."* | **`$0` Ultra** + signed **`cua-driver`** runs `triage_messages.py` over `Messages.app` (`AX` snapshots without clicking unread rows), filters out automated OTP/promo noise, and presents verbatim threads + drafts. | Crisp triage cards on your phone; nothing sends until you confirm. ``[Usage | API $0.00 • Ultra]`` |
| **`neon std full:`** *"Build a native 10-slide executive Google Slides deck from our Q4 metrics and verify every exported PNG."* | **Neon XHigh (`mode="full"`)** writes the layout engine, calls `gslides` & `gdrive` natively inside the API loop, exports all slide PNGs, and triggers **Strict Fresh-Eye Visual QA** before returning the Drive URL. | Live editable Google Slides deck with frontier layout quality — zero middle-man translation loss. |

---

## 🎛️ Field Guide: Mastering Every Subtle Routing Brain Lever (`v2.4.0`)

New users can run `welcome` anytime for an interactive walkthrough, or combine natural-language flags in **any order** at the top of a prompt:

| Pattern / Flag | Exact Behavior & When to Use It |
| :--- | :--- |
| ***(No prefix)*** | **`$0` Ultra End-to-End.** Everyday coding, quick questions, `Messages.app` triage, and routine Chrome/macOS actions at zero API cost. |
| **`neon:`** or **`carbon:`** *(default `full`)* | **"Full Stays Full" (`mode="full"`).** Runs 100% on raw **Gemini 4 Neon XHigh** (`thinking=xhigh`) or **Carbon High** (`thinking=high`) — including native `gslides`/`gdrive`/`gdocs`/`gsheets`/`gmail`/`gcalendar` CLIs, local MCPs (`mcp_server_call`), and `generate_image`. Only pure GUI/browser clicks delegate to `$0` Ultra (`delegate_cua_to_ultra`). |
| **`flex`** vs **`std`** *(e.g. `neon flex:`, `carbon std:`)* | **Half-Price Flex (`-50%`) vs Priority Standard.** Default `auto` runs `Standard` from `0–80%` of your daily cap and shifts to `Flex (-50%)` from `80–100%` (auto-upgrading `Flex → Std` on `>=75s` queue stalls or thinking collapse). *Nuance:* Use `flex` for 1-turn audits or budget runs; use `std` on long 20+ turn builds to hold ~90–95% implicit prompt cache hits across turns. |
| **`neon plan:`** / **`carbon flex plan:`** | **Explicit `Plan → $0 Ultra → Verify`.** Stretches a tight budget: API plans read-only, `$0` Ultra writes the middle code, and API audits `VERDICT: PASS/FAIL`. Never triggered unless you write `plan`. |
| **`carbon verify:`** *(+ attached PNGs/PDFs)* | **Blind Cold-Reader Audit (`mode="verify"`).** Pairs `Carbon High` with `disable_tools=True` on attached screenshots/slides so the auditor grades strictly what a human sees with zero builder bias. |
| **Brevity without IQ Nerfing** *(e.g. `"in <=100 words"`)* | Activates `concise=True` (short declarative sentences, zero filler) while keeping full `65536` output+thinking headroom (with 1-shot auto-recovery if a lower cap ever hits `MAX_TOKENS`) and honoring your exact chosen model (`carbon` vs `neon`). |
| **Session Pinning** | Say *"stay on carbon high std full for this session"* to pin a thread (`api_brain_session_pin`); say `ultra:` or `stop api` to unpin. |
| **Checkpoints & Wallet** | `resume <task_id>` (or `resume <task_id> std`) replays structured multi-turn history verbatim after any budget/wall-clock stop · `api status` · `set cap $20` · `bump +$15` (today-only bump, resets at local midnight). |

---

## 🗺️ Architecture & Component Reference

<details>
<summary><strong>Click to expand copyable Mermaid System Architecture Diagram</strong></summary>

```mermaid
flowchart TB
    Phone["📱 Mobile Phone<br/>Antigravity Mobile / Voice / Chat<br/>(Encrypted Remote Session)"]
    Host["⚡ Antigravity Host Plane on macOS ($0 Ultra Default)<br/>9 Skills · Subagents · Google Workspace OAuth · Strict Visual QA · launchd Crons"]

    subgraph E1["ENGINE 1 — api-brain MCP (Frontier Gemini 4 API · 40%+ Intelligence)"]
        Models["Gemini 4 Neon XHigh (thinking=xhigh)<br/>Gemini 4 Carbon High (thinking=high)"]
        Hybrid["Full Stays Full (Default): Native Workspace CLIs · mcp_server_call · generate_image<br/>+ Pure GUI CUA → $0 Ultra · Optional plan: (Plan → $0 Ultra → Verify)"]
        Guards["SQLite WAL Ledger ($10/day Cap · 80% → Flex -50% · 100% → $0 Ultra)<br/>Keychain-Only Auth · Async client.aio Watchdogs · 402 Fail-Fast · Resumable Checkpoints"]
        Models --> Hybrid --> Guards
    end

    subgraph E2["ENGINE 2 — Signed cua-driver >= 0.70.0 (Bare-Metal Desktop CUA · $0 Ultra)"]
        Sign["Official trycua/cua · Apple codesign Verified (com.trycua.driver / YCK386LBJ7)"]
        Chrome["Real Logged-In Chrome via CDP (existing_profile + semantic_v2 CLI batching)"]
        Native["Native macOS Apps via AX (element_token, batched run_steps, Messages.app Triage)"]
        Sign --> Chrome
        Sign --> Native
    end

    Opt["Optional Modular Rail: orcaslicer-mcp (6 tools) · Bambu H2D DfAM · 16:9 Lookbook Slides"]

    Phone <-->|"Remote Commands & [Usage] Receipts"| Host
    Host -->|"Explicit flags: neon: / carbon: / flex / plan"| E1
    Host -->|"Desktop, Chrome CDP, Native AX & Crons ($0)"| E2
    E1 -.->|"Pure GUI CUA ($0) & Optional plan: Handoff"| E2
    Host -.->|"Auto-enabled only when installed / requested"| Opt
```

</details>

### 1. Core Engines & MCP Servers
| Component | Role & Key Capabilities |
| :--- | :--- |
| **[`mcp_servers/api-brain-mcp/`](mcp_servers/api-brain-mcp/README.md)** *(runtime `v2.4.0`, 9 MCP tools)* | Raw Paid Gemini 4 (`Neon XHigh` & `Carbon High`) router with **"Full Stays Full"** native Workspace CLIs, `mcp_server_call` bridge, & Paid Gemini Image generation (`generate_image`), macOS Keychain & cross-OS `GEMINI_API_KEY` (`AQ.` / `AIza...`) auth, SQLite WAL daily cap, automatic `Flex -50%` throttling, async `client.aio` anti-stall streaming, `450`-turn fuse, `402` fail-fast, cache-preserving full-depth wrap-ups, 1-shot `MAX_TOKENS` recovery, structured checkpoint replay, CLI `--status`/`--version`/`--help`, and unified `[Usage | API + Daily + Ultra]` telemetry. |
| **[`deploy/bootstrap_cua_driver.sh`](deploy/bootstrap_cua_driver.sh)** *(official `cua-driver >= 0.70.0`)* | Installs/updates directly from [`trycua/cua`](https://github.com/trycua/cua) (zero bundled binaries), verifies Apple Developer `codesign` (`com.trycua.driver` / `TeamIdentifier=YCK386LBJ7`), and configures the persistent LaunchAgent safely. |

### 2. Flagship Skills (`skills/`)
| Skill | What It Unlocks |
| :--- | :--- |
| **[`antigravity-welcome`](skills/antigravity-welcome/SKILL.md)** | 60-second 4-step warm onboarding, "Two Engines" mental model, hidden-input macOS Keychain API key capture (`0` chat logs), and conversational daily cap setup. |
| **[`api-brain-routing`](skills/api-brain-routing/SKILL.md)** | Natural-language API flag routing (`neon std full`, `carbon flex plan`, `carbon verify`, `resume <id>`, `bump +$10`, session pinning) + **"Full Stays Full"** fidelity rules (`disable_tools`, `concise`, zero silent downgrades). |
| **[`macbook-ultra-cua`](skills/macbook-ultra-cua/SKILL.md)** | High-speed logged-in Chrome CDP (`semantic_v2` + CLI batching), Chrome autofill recovery, and native macOS `AX` `element_token` automation with AgentCursor hygiene. |
| **[`autonomous-launchd-cron`](skills/autonomous-launchd-cron/SKILL.md)** | Restart-proof macOS `launchd` recurring jobs via `bin/agy-cron-ctl.sh` and `bin/agy-cron-dispatch.sh` (with `MAINTENANCE.lock` deferral so upgrades never drop daily crons). |
| **[`high-speed-text-triage`](skills/high-speed-text-triage/SKILL.md)** | Low-latency voice & chat `Messages.app` (`iMessage`/`SMS`/`RCS`) triage controller with unread-preserving scan, pre-send target verification, and synthetic self-test suite. |
| **[`strict-visual-qa`](skills/strict-visual-qa/SKILL.md)** | Fail-closed independent fresh-eye visual QA subagent gate for UIs, slides, renders, and media (zero self-certification). |

### 3. Quick Command Cheat Sheet (After Install)
- **Everyday work & full desktop CUA (`$0` Ultra):** Just prompt normally — zero API spend.
- **Deep coding (`Neon XHigh`, half-price Flex `-50%`):** `neon flex: Refactor this module and add regression tests.`
- **Chief Architect + `$0` Ultra execution + Independent Audit:** `carbon flex plan: Redesign the Chrome automation pipeline and verify live.`
- **Wallet, resume & diagnostics:** `api status` · `set cap $15` · `bump +$5` · `resume <task_id>` · `welcome`

---

## 🔒 Security, Zero-Leakage & Atomic Zero-Downtime Lifecycle

- **Zero-Chat-Leak Keychain & Cross-OS Env Auth:** On macOS, `skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt` validates `AQ.` and `AIza...` Google AI Studio keys via a native hidden-input dialog and stores them in macOS Keychain (`antigravity-api-brain-gemini`) via `/usr/bin/security -i` stdin. On Linux/Windows/Docker, standalone `api-brain-mcp` reads `GEMINI_API_KEY` / `API_BRAIN_GEMINI_API_KEY` and stores state in `${XDG_DATA_HOME:-~/.local/share}/autobot-api-brain`. When delegating CUA steps to `agy -p`, API key environment variables are stripped from the child process.
- **Runtime Data Boundaries:** Routine browser/app inspection prefers structured `semantic_v2` DOM and `AX` text snapshots (`include_screenshot: false`) over continuous desktop video streaming. Official `cua-driver` is authored, signed, and Apple-notarized by **Cua AI, Inc.** (`com.trycua.driver` / `TeamIdentifier=YCK386LBJ7`) — never re-bundled or modified.
- **Fail-Closed Privacy & Supply-Chain Gate ([`security/privacy_gate.py`](security/privacy_gate.py)):** Enforced on every commit and release in GitHub Actions CI — blocks hardcoded home paths, API keys, OAuth/JWT/Slack/GitHub tokens, non-example emails, real phone numbers, UUIDv4 literals, private LAN IPs, high-entropy strings, SQLite DBs, and unallowlisted binaries across both working tree and full git history.
- **Two-Phase Atomic Upgrades & Instant Rollback ([`deploy/install_or_upgrade.py`](deploy/install_or_upgrade.py)):**
  - Runs a **5-source idle drain check** (`deploy/check_idle.py`), stages and runs offline `pytest` before touching live files, performs `<5ms` `os.replace()` swaps under `maintenance.lock`, enforces a fail-closed PID + `lstart >= mtime` restart gate before cutting over `GEMINI.md`/skills, and supports 1-command `python3 deploy/install_or_upgrade.py --rollback --unlock`.

---

## 🧩 Optional Modular Extensions

Keep your workstation lean — optional manufacturing and creative modules plug into the same host plane and only activate when installed or explicitly requested:
- **[`mcp_servers/orcaslicer-mcp/`](mcp_servers/orcaslicer-mcp/README.md)** *(auto-enabled only if `OrcaSlicer.app` is installed or `--with-orcaslicer` is passed)*: 6-tool headless OrcaSlicer & Bambu Lab MCP server (`orcaslicer_info`, `list_bambu_profiles`, `inspect_mesh`, `slice_plate`, `verify_bambu_plate`, `slice_non_planar_conical`).
- **[`bambu-h2d-ejection-slicer`](skills/bambu-h2d-ejection-slicer/SKILL.md) & [`dfam-h2d-production`](skills/dfam-h2d-production/SKILL.md):** Unmanned Bambu Lab H2D continuous production engineering — PLA+BVOH supports, bed-cooled sled ejection, 10-gate G-code audit, DfAM nesting, and coupled Monte Carlo + MuJoCo red-team simulation.
- **[`editorial-lookbook-slides`](skills/editorial-lookbook-slides/SKILL.md):** 16:9 architectural editorial Google Slides deck playbook.

---

## Frequently Asked Questions (FAQ)

### Does `autobot-gemini` use my OpenAI / Codex allowance?
No. `autobot-gemini` runs exclusively on Gemini API and Antigravity services, governed by API Brain's local SQLite daily cap (`$10/day` default). It never touches your ChatGPT Work, Skydive, or Codex usage allowance.

### How does `autobot-gemini` unlock 40% or more intelligence without blowing up my API bill?
Rather than turning on uncapped BYOK (which pays frontier token rates on every routine click and trivial chat), `autobot-gemini` keeps everyday turns at `$0` on Ultra while letting you route complex work to raw **Gemini 4 Neon XHigh** & **Carbon High** in either **"Full Stays Full" (`mode="full"`)** — where the API owns 100% of coding, Google Workspace CLIs, local MCPs, and image generation while delegating only pure GUI CUA to `$0` Ultra — or explicit **`Plan -> $0 Ultra -> Verify` (`plan:`)** budget-stretching mode. Combined with automatic half-price **Flex (`-50%`)** at `80%` of your daily cap and clean `$0` Ultra fallback at `100%`, you get uncompromised frontier intelligence under a hard daily ceiling.

### How does remote control from my mobile phone actually work?
Antigravity syncs sessions between your phone and your logged-in MacBook Pro. With `autobot-gemini` installed on your Mac, prompts you send by voice or text from your phone can invoke signed `cua-driver` (driving your real logged-in Chrome tabs, native macOS apps, and `Messages.app`), run local code/tests, trigger capped Gemini 4 Neon/Carbon reasoning, or install restart-proof `launchd` crons — then send back verified results and an exact 1-line `[Usage | ...]` spend receipt.

### How does `api-brain` prevent silent MCP stalls and mid-session crashes?
`api-brain` uses async `client.aio.models.generate_content_stream` with per-chunk idle watchdogs (`120s` Flex / `300s` Standard), `<1s` cancellation unblock, live chunk/thought/cost heartbeats via `api_brain_poll`, automatic `Flex -> Standard` upgrades on stalls or thinking-depth drops, HTTP `402` fail-fast on depleted credits, and resumable `0600` checkpoints (`resume <task_id>`).

### Will installing `autobot-gemini` overwrite my existing MCP servers or `GEMINI.md` rules?
No. `deploy/merge_configs.py` merges only `cua-driver`, `api-brain`, and (when present/requested) `orcaslicer` into `mcp_config.json`, merges only `turn-usage-telemetry` into `hooks.json`, and updates only the fenced `<!-- BEGIN AUTOBOT-GEMINI -->` block inside `GEMINI.md` — creating a full rollback snapshot first.

### Is my Gemini API key safe from chat transcripts?
Yes. `antigravity-welcome` never asks you to paste keys into chat. It runs `skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt`, capturing your key via a native macOS hidden-input dialog and storing it strictly in macOS Keychain (`antigravity-api-brain-gemini`).

---

## Fork, Customize & LLM Discovery

- **Fork & Extend Safely:** See [`CONTRIBUTING.md`](CONTRIBUTING.md) for adding custom skills, MCP servers, and personal `GEMINI.md` rules that survive upstream upgrades.
- **LLM & Agent Crawlers:** Machine-readable summaries live in [`llms.txt`](llms.txt), [`llms-full.txt`](llms-full.txt), and [`CITATION.cff`](CITATION.cff).
- **Flagship Web Docs:** [`https://demeyer1.github.io/autobot-gemini/`](https://demeyer1.github.io/autobot-gemini/)
