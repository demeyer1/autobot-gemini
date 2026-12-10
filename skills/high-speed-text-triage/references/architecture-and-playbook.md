# High-Speed Text Message Triage: Architecture & Playbook

This reference captures the complete operational specification for `high-speed-text-triage`, built for Antigravity / Gemini + `cua-driver` on macOS `Messages.app`.

---

## 1. Architectural Separation: Owner vs. Single Controller

| Role | Responsibilities | Hard Boundaries |
|---|---|---|
| **Owner** (Primary Gemini session) | Emits exact verbatim readouts, interprets shorthand commands, binds decisions strictly to what the user heard/saw, forwards complete bound actions. | Never stalls delivery for administrative work, inbox counting, model discussions, or rereading unchanged instructions. Never paraphrases controller text inside quotation marks. |
| **Controller** (`triage_messages.py` + `cua-driver`) | Operates native `Messages.app` (`pid`, `window_id`), captures full rendered text & media/reactions, maintains the 2–4 item volatile read-ahead cache, preserves unread flags, executes bound actions, verifies rendered results. | Only **one** controller operates `Messages.app` at a time. Never clicks unread rows during `scan`. Never retries an ambiguous/uncertain send without reconciling UI state first. |

---

## 2. Dual-Backend Fast Retrieval (`cua-ax` Primary + `sqlite` Acceleration)

### `cua-ax` Primary Backend (Zero TCC Prompts)
- On macOS installations where Full Disk Access is not granted to the host terminal/IDE (`~/Library/Messages/chat.db` returns `PermissionError`), `cua-driver` (`com.trycua.driver`) already holds Accessibility + Screen Recording permissions and inspects `Messages.app` in ~120–250 ms via `get_window_state(..., include_screenshot=false)`.
- **Leftover Search Filter Handling**: If `[1] AXTextField` (`AXSearchField`) contains non-empty filter text (e.g. `"Acme"`), `Messages.app` displays `AXGroup (Search results)` instead of `AXGroup (Conversations)`.
  - During live triage: clear the search filter via `[2] AXButton (Clear text)` before scanning `AXGroup (Conversations)`.
  - During `--preserve-ui` checks/dry-runs: record `original_search` and `original_window_title`, clear search temporarily to inspect `AXGroup (Conversations)`, restore `original_search` via `set_value` on `AXSearchField`, and assert `window_title` remained unchanged.
- **Unread-Safe Sidebar Scanning**: Every row inside `AXGroup (Conversations)` exposes its full metadata in its AX description and actions without clicking into the row:
  - Unread state: `, Unread,` in row text AND `name:mark as read` in `actions` (vs `name:mark as unread` when already read).
  - Pinned state: `, Pinned` in row text AND `name:unpin` in `actions` (vs `name:pin <name>`).
  - Muted state: `, Muted,` in row text AND `name:hide alerts, on` in `actions`.
  - Sender/group title, preview snippet, media hint (`Attachment: 1 Video`, etc.), and display timestamp.

### `sqlite` Fast Path (When Full Disk Access Is Readable)
- Automatically selected if `os.access("~/Library/Messages/chat.db", os.R_OK)` succeeds (can be overridden with `--backend sqlite|cua-ax`).
- Reads `chat`, `chat_message_join`, `message`, and `handle` in `?mode=ro` read-only URI mode, decoding both `message.text` and CoreData `NSAttributedString` (`attributedBody` binary stream).
- Resolves handles via `AddressBook-v22.abcddb` when readable.

---

## 3. Queue Classification & Procedural Selection

Selection is **procedural** rather than score-driven:

1. **Default selection**: Newest **unread** conversation by observed chronological activity (`Pinned` placement does not boost read or older pinned rows ahead of newer unread ones).
2. **Explicit target override**: If the user names a sender, group, or timeframe, jump directly to that target.
3. **Bucket separation**:
   - `human_1on1`: Direct 1:1 human conversations (prioritized first among unread).
   - `group`: Multi-participant human threads.
   - `otp_or_automated`: Shortcodes (5–6 digits), 2FA/OTP codes (`verification code`, `security code`, `OTP`), marketing opt-outs (`Reply STOP to unsubscribe`), and automated transactional/card/carrier bots (`AlertBot:`, `FedEx`, `UPS`, muted automated alerts). Shown after human threads or filtered unless `--include-noise` is passed.
4. **Suppression of handled items**: Conversations marked `handled` or within an active `snoozed` window are skipped unless a newer inbound message changes the thread fingerprint (`latest_msg_sha256`) or `--all` is requested.

---

## 4. Reading Boundary, Verbatim Presentation & Media Rules

### 30-Minute / Unread-Divider Boundary
- If an unread divider or valid session boundary is visible in `AXGroup (Messages)`, read everything after it.
- Otherwise, read the newest incoming run bounded above by either a visible outgoing message (`You` / `Your iMessage`) or an inter-message time gap **> 30 minutes**.
- If the newest visible bubble is outgoing, include the immediately preceding incoming run for context.
- Label scope **`latest`** whenever an exhaustive unread boundary is not confirmed.

### Presentation Templates
- **Voice Mode (1 sentence/utterance per message, no raw IDs/JSON)**:
  > `Jordan at 3:15 PM: "Landing at Terminal 2 in ten minutes."`
  - Or with suggested reply only when natural/requested:
  > `Jordan at 3:15 PM: "Landing at Terminal 2 in ten minutes." Want to reply or leave it unread?`
- **Chat / Text Card Format**:
  ```markdown
  ### [1/N] <Sender / Group> · <Service> · <Scope: latest | unread>
  - **Time**: <Timestamp>
  - **Message (verbatim)**:
    > <Full exact message text>
  - **Context**: <Group speakers / resolved phone aliases / attachments / tapbacks>
  - **Draft options** (no em dashes, no AI attribution):
    1. `<Short direct reply>`
    2. `<Alternative reply if relevant>`
  ```

### Media & Reactions
- A ready photo and its immediately associated caption may be read together in screen order while retaining distinct action identities.
- Pending media is noted honestly (`"photo still loading"`); a pending note never satisfies presentation for `mark read`.
- Late-arriving media is introduced under its original exchange; earlier replies never auto-discard or duplicate onto late media.
- Inaccessible attachments are reported honestly as inaccessible — never guessed or fabricated.

---

## 5. Read-Ahead Volatile Cache Specification

- **Target capacity**: `2` successor conversations by default; expand to `3` or `4` only after genuine buffer misses.
- **Freshness TTL**: `90` seconds from `observed_at` (reusing an entry never refreshes `observed_at`).
- **Size bounds**: Max `40,000` characters per cached entry; max `160,000` encoded bytes across all cached successors.
- **Identity binding**: Each cached entry binds `{thread_key, title, service, kind, participants_sha256, latest_msg_sha256, observed_at}`. Any decision binds to both `thread_key` and `latest_msg_sha256` to reject stale or out-of-order execution.

---

## 6. Natural Voice Rules & Audience Modes

| Audience Mode | Selection Rule | Style |
|---|---|---|
| `work-internal` | Teammates / internal ops regardless of channel. | Brief, conversational, decision/next-action focused. On the first internal work message of a new calendar day before noon (`< 12:00`), prepend natural `"Good morning"` unless overridden or thread is already active today. |
| `work-external` | Customers, investors, vendors, external partners. | Clear, credible, concrete context, polite without fluff. |
| `personal` | Family, friends, personal contacts. | Warm, natural, concise, matching thread familiarity. |

**Mandatory Guardrails (`draft-check`)**:
- **Zero em dashes (`—`)** — replace with commas, parentheses, colons, or separate sentences.
- **Zero AI attribution** — reject any phrase mentioning AI, Claude, ChatGPT, Gemini, assistant boilerplate (`Hope this helps!`, `Happy to help!`, `Let me know if you have any questions`, `I hope this message finds you well`).
- **Concise SMS length & plain text** — avoid markdown headers or multi-level bullet clutter unless explicitly requested.

---

## 7. Body-Free Persistent State Schema (`state.json`)

Stored at `~/.gemini/ultra-cua/text-triage/state.json` (`0600` file, `0700` parent directory, `fcntl` locked, atomic write + `fsync`, non-symlink check):

```json
{
  "schema_version": 1,
  "body_free": true,
  "updated_at": "2026-11-17T15:20:00-08:00",
  "threads": {
    "<thread_sha256>": {
      "thread_sha256": "<64-hex>",
      "participants_sha256": "<64-hex>",
      "service": "imessage",
      "kind": "direct",
      "status": "handled|skipped|snoozed|unread",
      "watermark_msg_sha256": "<64-hex>",
      "snooze_until": null,
      "updated_at": "2026-11-17T15:20:00-08:00"
    }
  },
  "operations": [
    {
      "op_id": "<uuid-or-hash>",
      "thread_sha256": "<64-hex>",
      "operation": "send|verify_unread|mark_read|mark_unread",
      "proof_state": "resolved|ambiguous|blocked",
      "draft_sha256": "<64-hex-or-null>",
      "attempt_count": 1,
      "verified_at": "2026-11-17T15:20:00-08:00"
    }
  ]
}
```

Body-bearing keys (`body`, `card`, `contact`, `draft`, `message`, `name`, `phone`, `preview`, `recipient`, `text`) are strictly prohibited and rejected before writing to `state.json`.
