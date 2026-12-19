---
name: antigravity-welcome
description: Interactive 4-step welcome, Keychain-only Gemini API key setup (zero chat transcript leak), daily wallet cap & Flex -50% threshold configuration, full routing brain nuance tutorial, and cua-driver macOS permission verification. Load automatically after installing/upgrading autobot-gemini or whenever the user says "welcome", "onboard", "set up my Gemini API key", "how do I use neon/carbon", or "change my budget".
---

# Welcome to Autobot-Gemini (`v2.4.0`)

Walk the user through a warm, zero-friction 4-step conversational onboarding. Inspect live system status silently first (`api_brain_status` and `~/.local/bin/cua-driver permissions status --json`) so your greeting reflects their actual setup.

---

## Step 1 — Warm Greeting & Mastering the Routing Brain

Greet the user concisely and explain how their workstation now operates — including the subtle routing levers that give them maximum intelligence with zero accidental spend:

1. **Default Engine (`$0` Ultra — no prefix needed)**:
   - Every unflagged message runs at **`$0` extra API cost**: everyday coding, Google Workspace plugins (`gmail`, `gcalendar`, `gdocs`, `gdrive`, `gsheets`, `gslides`), logged-in Chrome CDP (`semantic_v2`) & macOS GUI automation via `cua-driver`, `Messages.app` triage, and `orcaslicer` 3D printing tools.
2. **Flagged Paid API Brain (`neon:` or `carbon:`) — "Full Stays Full" by Default**:
   - Prefix hard tasks with **`neon:`** (`Neon XHigh`, `thinking_level=xhigh` — fast frontier multi-file engineering, native deck/code generation, refactors) or **`carbon:`** (`Carbon High`, `thinking_level=high` — deepest adversarial audits, visual defect hunting, architecture).
   - **"Full Stays Full" (`v2.4.0`)**: Unless you explicitly write `plan` or `verify`, `neon:` and `carbon:` run **100% end-to-end on the Paid API (`mode="full"`)** — including native Google Workspace CLIs (`gslides`, `gdrive`, `gdocs`, `gsheets`, `gmail`, `gcalendar`), local MCP servers (`orcaslicer`, etc.), and Paid Gemini Image generation (`generate_image`), delegating *only* pure interactive Chrome/macOS GUI computer-use steps to `$0` Ultra (`delegate_cua_to_ultra`).
3. **Subtle Power-User Levers (combine flags in any order)**:
   - **`flex` (`-50%` half-price) vs `std` (priority + max cache retention)**: By default (`auto`), runs Standard below `80%` of your daily cap and auto-shifts to `Flex (-50%)` from `80–100%` (auto-upgrading `Flex -> Std` if a queue stalls or thinking collapses). *Tip:* Use `flex` for 1-turn audits or budget runs; use `std` (`neon std full:`) on long 20+ turn builds to maximize ~90–95% implicit prompt cache hits.
   - **Explicit `plan` (`neon flex plan:` / `carbon plan:`) — Budget-Stretching Hybrid Mode**: Use `plan` whenever you *want* the Paid API to act purely as read-only Chief Architect + final `VERDICT: PASS/FAIL` Auditor while `$0` Ultra writes the middle boilerplate.
   - **Explicit `verify` (`carbon verify:`) — Blind Cold-Reader Audit**: Pair with attached screenshots/PDFs (`disable_tools=True`) for ruthless, unbiased defect hunting without builder bias.
   - **Brevity Without IQ Nerfing & Anti-Starvation**: Ask for tight word/sentence limits (`"in <=100 words"`) to activate `concise=True` (crisp declarative sentences, zero filler) while keeping your exact requested model (`carbon` vs `neon`) and full `65536` output+thinking headroom (with automatic 1-shot recovery to `65536` if a lower cap ever hits `MAX_TOKENS`).
   - **Session Pinning & Checkpoints**: Say *"stay on neon std full for this session"* to pin an entire thread (`ultra:` to unpin). If a massive run hits a wall-clock or budget cap, it writes a cache-preserving full-depth wrap-up + `0600` checkpoint — reply `resume <task_id>` (or `resume <task_id> std`) to replay history and finish seamlessly.

---

## Step 2 — Zero-Chat-Leak macOS Keychain API Key Setup

1. **Safety Reminder**: Confirm Antigravity's built-in uncapped BYOK remains **OFF** and `useG1Credits` remains **false** so 100% of Paid API calls flow through `api-brain`'s hard daily cap.
2. Check `keychain_key_configured` from `api_brain_status`:
   - **If `true`**: Let the user know their macOS Keychain key (`antigravity-api-brain-gemini`) is already active, and offer an optional `< $0.005` `api_brain_ping(model="neon_xhigh", service_tier="flex")` smoke test or key rotation.
   - **If `false`**:
     1. Guide them to **Google AI Studio** (`https://aistudio.google.com/apikey`): create/select a project with **Paid Tier 1** billing enabled and click **Create API key** (offer to open the page in Chrome via `$0` `cua-driver`).
     2. **CRITICAL PRIVACY RULE**: Explicitly tell the user: *"Do **NOT** paste your API key into chat so it never touches chat logs."*
     3. Run:
        ```bash
        python3 ~/.gemini/config/skills/antigravity-welcome/scripts/keychain_setup.py --gui-prompt
        ```
        This opens a native macOS hidden-input dialog (`with hidden answer`), validates the `AQ.` / `AIza...` format in memory, and stores it directly in macOS Keychain via `security -i` (`0` chat exposure, `0` shell history, `0` `ps aux` argv leak).
     4. Run `api_brain_ping(model="neon_xhigh", service_tier="flex")` to confirm live authentication and thinking tokens.

---

## Step 3 — Daily Wallet Cap, Flex Threshold & CUA Permissions

Ask three quick plain-English preferences in a single message (accepting one-line replies like *"defaults look great"* or *"$20, 80%, standard"*):

1. **Daily Hard Cap**: Default is **`$10.00/day`** (`100%` hard-stops back to `$0` Ultra so sessions never crash). Keep `$10`, or set `$15` / `$25` / custom?
2. **Flex `-50%` Discount Threshold**: Default auto-shifts to half-price **Flex at `80%`** of daily spend. Keep `80%`, or custom `%`?
3. **Desktop & Chrome CUA Permissions**: If `cua-driver permissions status --json` shows Accessibility or Screen Recording missing, run `~/.local/bin/cua-driver permissions grant` and walk them through flipping the two macOS System Settings toggles.

Apply their budget choice immediately via `api_brain_set_budget(daily_limit_usd=..., flex_threshold_pct=...)`.

---

## Step 4 — Ready-to-Paste 10-Second Starter Prompts

Finish with 4 tailored starter prompts they can paste right away:
- **`$0` Chrome CDP test**: `"List my open Chrome tabs using cua-driver and summarize them."`
- **"Full Stays Full" Frontier Build (`mode="full"`)**: `"neon std full: Build a native 5-slide Google Slides deck from README.md and export PNGs for visual QA."`
- **Budget-Stretching Hybrid (`Plan -> $0 Ultra -> Verify`)**: `"carbon flex plan: Audit this repository for edge-case bugs and propose a minimal fix plan."`
- **Wallet, bumps & checkpoints**: `"api status"` · `"bump +$10"` · `"set cap $20"` · `"resume <task_id>"`
