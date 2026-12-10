---
name: autonomous-launchd-cron
description: Fully autonomous, restart-proof macOS launchd scheduling for standing recurring Antigravity jobs using agy-cron-ctl.sh and agy-cron-dispatch.sh. Use whenever scheduling any recurring daily/weekly/hourly workflow instead of fragile chat-scoped schedule(IsDaemon=True) timers.
---

# Autonomous Launchd Cron Scheduling (`agy-cron-ctl.sh`)

Chat-scoped `schedule(IsDaemon=True)` timers die silently whenever Antigravity's `language_server` restarts and accumulate context bloat inside a single conversation. Use macOS `launchd` LaunchAgents (`~/Library/LaunchAgents/com.autobot.agy-cron.<job-id>.plist`) for **all standing recurring workflows**.

## When to Use What

- **Standing / recurring jobs (daily, weekly, hourly):** Always install via `~/.local/bin/agy-cron-ctl.sh` (`launchd` + fresh-context `agy -p` on Ultra `$0` API spend, with automatic `MAINTENANCE.lock` upgrade deferral). Zero manual dashboard clicks required; survives crashes, server restarts, app updates, and Mac reboots.
- **Short in-session timers / one-shot same-day checks:** Use the `schedule` tool (`DurationSeconds` or non-daemon single-shot).

## Standard Install Flow

1. Write a clean, self-contained prompt file to:
   `~/.gemini/config/autonomous-crons/<job-id>/prompt.md`
   - Include any auto-stop condition (e.g., create `COMPLETED` flag and run `~/.local/bin/agy-cron-ctl.sh disable <job-id>`).
2. Install & bootstrap autonomously:
   ```bash
   ~/.local/bin/agy-cron-ctl.sh install \
     --job-id <job-id> \
     --hour <0-23> \
     --minute <0-59> \
     [--weekday <0-6>] \
     --prompt-file "$HOME/.gemini/config/autonomous-crons/<job-id>/prompt.md" \
     --model "Gemini 4 Neon (XHigh)" \
     --timeout "7200s" \
     [--workdir /abs/path] \
     [--external-lock /abs/path/active.lock] \
     [--stop-flag "$HOME/.gemini/config/autonomous-crons/<job-id>/COMPLETED"] \
     [--done-glob '/abs/path/evidence/{DATE}-*.json']
   ```
3. Verify immediately:
   ```bash
   ~/.local/bin/agy-cron-ctl.sh status
   ~/.local/bin/agy-cron-ctl.sh dry-run <job-id>
   ```

## Operations & Failure Visibility

- **Logs & History:** `~/.gemini/antigravity/cron_logs/<job-id>/latest.json` and `~/.gemini/antigravity/cron_logs/history.jsonl`.
- **Failures:** Logged to `~/.gemini/antigravity/cron_logs/FAILURES.log` plus native macOS notification on non-zero exit/error/timeout.
- **Pause / Resume:** `~/.local/bin/agy-cron-ctl.sh disable <job-id>` / `~/.local/bin/agy-cron-ctl.sh enable <job-id>`.
