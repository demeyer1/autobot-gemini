---
name: high-speed-text-triage
description: >-
  High-speed interactive text message (iMessage, SMS, RCS) triage workflow for macOS Messages.app.
  Use when the user asks for "high-speed text message triage", "text triage", "triage my messages",
  "iMessage triage", "voice text triage", or wants to rapidly scan, read verbatim, skip/keep unread,
  snooze, mark read, draft replies in their natural voice, or send replies across unread/recent texts.
---

# High-Speed Text Message Triage

Turn text triage into a low-latency, continuous decision loop over macOS `Messages.app` (`iMessage`, `SMS`, `RCS`) using `cua-driver` (with optional read-only SQLite acceleration when Full Disk Access is enabled).

> **Maintenance / Dry-Run Exception**: Explicit requests to explain, inspect, edit, test, or run in read-only `--preserve-ui` dry-run mode are **maintenance**. Never click unread conversations, alter read/unread badges, or send messages during maintenance or dry-run checks.

---

## Core Architecture: Owner + Single Messages Controller

Divide presentation/decisions from native app control so speech/output never stalls on UI work and `Messages.app` never receives concurrent mutations:

1. **Owner (Primary Gemini Session — Voice or Chat)**:
   - Delivers **one complete message** at a time (or a ready photo paired with its observed caption), **verbatim by default**. Summaries are emitted only when explicitly requested and must be labeled `Summary:`.
   - Emits **no setup announcement** before the first readout and **no unsolicited narration** of the rest of the queue.
   - Binds each user decision strictly to what was actually published/heard (`published != emitted != actually heard`), never letting background cache updates interrupt or authorize extra spoken output.
2. **Single Messages Controller (`scripts/triage_messages.py` + `cua-driver`)**:
   - Only **one** controller operates `Messages.app` at a time.
   - For multi-turn or live voice sessions, the Owner may dispatch one persistent `self` subagent (`Role: "Messages Triage Controller"`) via `invoke_subagent` and exchange verbatim readouts, 2-successor read-ahead updates, and target-bound decisions over `send_message`; for single-turn or dry-run checks, invoke [triage_messages.py](./scripts/triage_messages.py) directly inline.
   - Uses [triage_messages.py](./scripts/triage_messages.py) (`cua-ax` primary path via `cua-driver` with `include_screenshot: false`, or read-only `sqlite` when FDA permits) to scan the sidebar **without clicking unread rows**, capture complete rendered transcripts, prepare **2 successor conversations** in a volatile read-ahead cache (expanding to 3–4 only after real misses), preserve unread state, verify target bindings, and confirm rendered sends.

---

## Trigger & Mode Resolution

| User Intent | Action |
|---|---|
| `"High-speed messaging triage"`, `"Text triage"`, `"Triage my messages"`, `"iMessage voice triage"` | Start live triage on the newest unread conversation by observed activity (not pinned placement). |
| Explicit target (`"Check texts from Jordan"`, `"Text Alex saying..."`) | Override queue order with that explicit target; clarify if recipient is ambiguous. |
| Warm resume after pause | Retain current cursor, volatile read-ahead cache, and outcomes. |
| Fresh start after `stop` / `done` | Do not silently resume canceled work; start a clean scan. |
| Maintenance / inspect / `--preserve-ui` dry-run | Run read-only inspection only; restore any pre-existing search filter and keep unread rows untouched. |

---

## End-to-End Triage Workflow

### Phase 1: Fast Queue Acquisition (`scan`)
Run the helper CLI to inspect `Messages.app` without clicking unread threads:
```bash
~/.gemini/config/skills/high-speed-text-triage/scripts/triage_messages.py scan --limit 15 --json
```
*(Add `--preserve-ui` during read-only checks or tests so any active search filter and open thread are restored immediately.)*

- **Search Filter Guard**: If `Messages.app`'s search field contains leftover text, `scan` clears it to read `AXGroup (Conversations)` (and restores it when `--preserve-ui` is passed).
- **Procedural Ranking (Not Score-Based)**:
  1. Newest **unread** conversation by observed activity first (pinned conversations are not boosted over newer unread ones unless unread).
  2. `human_1on1` and `group` threads appear before `otp_or_automated` noise (2FA codes, `Reply STOP` promos, automated bank/carrier/card alerts), while keeping noise accessible via `--include-noise`.
  3. Already-handled conversations remain suppressed unless new incoming content arrives.

### Phase 2: Read Complete Context (`thread`) & Publish First Message
When entering a conversation (or inspecting the currently open thread during dry-run):
```bash
~/.gemini/config/skills/high-speed-text-triage/scripts/triage_messages.py thread --target "<Conversation Title>" --json
```
- **Practical Boundary Rule**: Use an already-visible unread divider or session boundary when present; otherwise bound the newest incoming run by the preceding visible sent message or a **>30-minute gap**. Label scope **`latest`** unless an exhaustive unread boundary is established — never claim `"all unread"` from a partial scroll.
- **Verbatim Readout Format**:
  - **Voice mode**: Crisp, direct, zero raw IDs/paths/JSON: `<Sender> (<Group if group>, <Time>): <Verbatim message text>`. Offer 1–2 short natural reply options only when helpful or asked, without repeating a rigid boilerplate prompt after every bubble.
  - **Chat / Text mode**: Compact Triage Card (Thread, Service, Scope `latest` vs `unread`, Verbatim Message, Sender Context/Aliases, Recommended Action + 1–2 Reply Drafts).
- **Read-Ahead Cache**: Silently prefetch 2 successor conversations while the user listens or decides (TTL 90s, 40k char per-entry / 160k byte total cap, never renewed on reuse).

### Phase 3: Shorthand Decision Commands
Interpret natural user commands and bind them to the **currently heard/visible target**:

| Command | Behavior |
|---|---|
| `next` | Advance one unheard message (staying in the same conversation if unread bubbles remain). |
| `skip` / `leave unread` / `move on` | Leave/restore conversation as **unread** (`mark --status unread`) and advance to the next thread. |
| `mark read` / `no reply` | Record read intent once known current items (including pending media) have been presented; pause defers, stop cancels. |
| `reply saying [exact text]` | Target-bound send once (run `draft-check`, then `send --confirm-send` after user confirmation/explicit complete send instruction). |
| `reply` (no wording) / `draft a reply` | Present 1–2 drafts matching audience & voice rules; do not consume item or send yet. |
| `repeat` / `full text` / `go back` | Re-read cached text without re-executing its prior mutation. |
| `history` / `from the beginning` | Scroll/retrieve earlier messages chronologically; report honestly if beginning cannot be proven. |
| `text [name] saying [text]` | Resolve exact endpoint in Messages (or one focused read-only Contacts check); clarify if ambiguous. |
| `react` / `heart` / `like` / `[emoji]` | Apply native reaction or send the emoji as text per command. |
| `delete it` / `delete this conversation` | Keep scope narrow (`delete it` = single identified message only; conversation delete requires explicit scope). |
| `hold on` / `pause` | Halt new work, defer read intent, keep queued decisions. |
| `stop` / `done` | Cancel unsubmitted actions and prefetch. |
| `stop speaking` / `shut up` | Silence spoken output immediately without acknowledgment. |

**Compound choices** (e.g., `"reply saying Sounds good, and move on"`) execute all named parts bound to their target once and advance once.

### Phase 4: Drafting, Voice Rules & Pre-Send Guardrails
Before staging or sending any reply, always run `draft-check`:
```bash
~/.gemini/config/skills/high-speed-text-triage/scripts/triage_messages.py draft-check --target "<Exact Title>" --body "<Draft>" --json
```

Enforced drafting rules:
1. **Wording Hierarchy**: (1) User's explicit wording & corrections, (2) recipient/thread facts, (3) natural human voice, (4) plain clarity.
2. **Audience Modes**: `work-internal` (brief, conversational, action-focused; prepend natural `"Good morning"` on the first internal work message of a new calendar day before noon unless overridden or exchange is underway), `work-external` (clear, credible, concrete), `personal` (warm, natural, concise). Channel is only a tiebreaker.
3. **Hard Prohibitions**:
   - **No em dashes (`—`)** anywhere in drafted communications.
   - **Zero AI attribution** (`As an AI`, `Hope this helps!`, `Let me know if you have any questions`, robotic sign-offs, etc.).
   - **No SMS-unfriendly markdown formatting** (`#` headings, code fences, boilerplate bullets).

### Phase 5: Target-Bound Execution & Rendered Verification (`send` / `mark`)
Never send without explicit authorization and exact target verification:
```bash
~/.gemini/config/skills/high-speed-text-triage/scripts/triage_messages.py send --target "<Exact Title>" --body "<Draft>" --confirm-send --json
```
Before sending, verify:
- Both `AXTextField[id=messageBodyField].help` and the thread header `AXPopUpButton` match `--target` (`participants_sha256` / exact title).
- No unrelated pre-existing composer draft is overwritten.

After sending, verify the rendered UI shows:
1. One matching outgoing bubble in `AXGroup (Messages)`.
2. Cleared composer (`iMessage` / `Text Message` placeholder restored).
3. No `"Not Delivered"` / failure indicator.
4. No duplicate outgoing message and no AI attribution.

If an action is uncertain, **do not blindly retry** — reacquire native state and reconcile first. If restoring unread status fails (`Mark as Unread`), stop opening additional unread threads and continue from cached reads while reporting the exact failure.

---

## Persistent State & References

- Body-free operational state is saved atomically at `~/.gemini/ultra-cua/text-triage/state.json` (`0600` file inside `0700` dir, `fcntl` locked, storing SHA-256 thread/participant/draft fingerprints and outcomes `handled|skipped|snoozed|unread` — never persisting raw message bodies or contact dumps).
- Read [architecture-and-playbook.md](./references/architecture-and-playbook.md) for the complete reference covering voice card formatting, media/tapback rules, cache bounds, recovery edge cases, and `cua-ax` vs `sqlite` mechanics.
