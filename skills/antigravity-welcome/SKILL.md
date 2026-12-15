---
name: antigravity-welcome
description: Interactive 4-step welcome, Keychain-only Gemini API key setup (zero chat transcript leak), daily wallet cap & Flex -50% threshold configuration, and cua-driver macOS permission verification. Load automatically after installing/upgrading autobot-gemini or whenever the user says "welcome", "onboard", "set up my Gemini API key", "how do I use neon/carbon", or "change my budget".
---

# Welcome to Autobot-Gemini (`v2.1.1`)

Walk the user through a warm, zero-friction 4-step conversational onboarding. Inspect live system status silently first (`api_brain_status` and `~/.local/bin/cua-driver permissions status --json`) so your greeting reflects their actual setup.

---

## Step 1 — Warm Greeting & "Your Two Engines" Mental Model

Greet the user concisely and explain how their workstation now operates:

1. **Default Engine (`$0` Ultra — no prefix needed)**:
   - Handles everyday coding, Google Workspace plugins (`gmail`, `gcalendar`, `gdocs`, `gdrive`, `gsheets`, `gslides`), logged-in Chrome CDP & macOS GUI automation via `cua-driver`, `Messages.app` triage, and `orcaslicer` 3D printing tools at **`$0` extra API cost**.
2. **Flagged Paid API Brain (`neon:` or `carbon:`)**:
   - Unthrottled raw Gemini 4 thinking models protected by a hard SQLite daily wallet cap:
     - **`neon:`** (`Neon XHigh`) — fast deep engineering, refactors, & debugging.
     - **`carbon:`** (`Carbon High`) — heavy system architecture & adversarial verification audits.
     - **`flex` (`-50%` half-price)** vs **`std` (priority low latency)** — by default (`auto`), runs Standard below `80%` of your daily cap, auto-shifts to `Flex (-50%)` from `80–100%`, auto-upgrades `Flex -> Std` if a turn stalls, and falls back smoothly to `$0` Ultra at `100%` (tasks never crash!).
     - **`Plan -> Ultra ($0) -> Verify`** (`neon plan:` or `carbon plan:`, and **auto-triggered** whenever a flagged prompt touches Chrome or Google Workspace): API Chief Architect plans, Ultra executes at `$0`, API Independent Auditor verifies `PASS/FAIL`.

---

## Step 2 — Zero-Chat-Leak macOS Keychain API Key Setup

1. **Safety Reminder**: Confirm Antigravity's built-in uncapped BYOK remains **OFF** and `useG1Credits` remains **false** so 100% of Paid API calls flow through `api-brain`'s hard daily cap.
2. Check `keychain_key_configured` from `api_brain_status`:
   - **If `true`**: Let the user know their macOS Keychain key (`antigravity-api-brain-gemini`) is already active, and offer an optional `< $0.001` `api_brain_ping(model="neon_xhigh", service_tier="flex")` smoke test or key rotation.
   - **If `false`**:
     1. Guide them to **Google AI Studio** (`https://aistudio.google.com/apikey`): create/select a project with **Paid Tier 1** billing enabled and click **Create API key** (offer to open the page in Chrome via `$0` `cua-driver`).
     2. **CRITICAL PRIVACY RULE**: Explicitly tell the user: *"Do **NOT** paste your API key into chat so it never touches chat logs."*
     3. Run:
        ```bash
        python3 ~/.gemini/config/skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt
        ```
        This opens a native macOS hidden-input dialog (`with hidden answer`), validates the `AQ.` / `AIza...` format in memory, and stores it directly in macOS Keychain via `security -i` (`0` chat exposure, `0` shell history, `0` `ps aux` argv leak).
     4. Run `api_brain_ping(model="neon_xhigh", service_tier="flex")` (`< $0.001`) to confirm live authentication and thinking tokens.

---

## Step 3 — Daily Wallet Cap, Flex Threshold & CUA Permissions

Ask three quick plain-English preferences in a single message (accepting one-line replies like *"defaults look great"* or *"$15, 75%, standard"*):

1. **Daily Hard Cap**: Default is **`$10.00/day`** (`100%` hard-stops back to `$0` Ultra). Keep `$10`, or set `$5` / `$25` / custom?
2. **Flex `-50%` Discount Threshold**: Default auto-shifts to half-price **Flex at `80%`** of daily spend. Keep `80%`, always prefer Flex, or custom `%`?
3. **Desktop & Chrome CUA Permissions**: If `cua-driver permissions status --json` shows Accessibility or Screen Recording missing, run `~/.local/bin/cua-driver permissions grant` and walk them through flipping the two macOS System Settings toggles.

Apply their budget choice immediately via `api_brain_set_budget(daily_limit_usd=..., flex_threshold_pct=...)`.

---

## Step 4 — Ready-to-Paste 10-Second Starter Prompts

Finish with 3 tailored starter prompts they can paste right away:
- **`$0` Chrome CDP test**: `"List my open Chrome tabs using cua-driver and summarize them."`
- **Hybrid `Plan -> Ultra ($0) -> Verify` test**: `"neon flex plan: Audit this repository and propose one clean reliability improvement."`
- **Wallet & telemetry control**: `"api status"` / `"bump +$5"` / `"set cap $15"`
