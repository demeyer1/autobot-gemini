#!/usr/bin/env python3
"""Antigravity Stop hook guaranteeing every top-level turn ends with exact API + Ultra usage telemetry.

- Zero overhead (5ms allow) when the agent already appended a trailing `[Usage | ...]`.
- Skips child subagents, swarm/workflow workers, and delegated api-brain CUA subagents.
- Guards against infinite loops via `continuationActive`.
- Never blocks or crashes on error (fails open to `{"decision": "allow"}`).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from telemetry import (
    compute_turn_stats,
    has_trailing_usage_footer,
    is_child_or_worker_conversation,
    read_ultra_transcript_usage,
)


def evaluate_stop_hook(payload: dict) -> dict:
    try:
        # Immediately skip delegated api-brain CUA subagents
        if os.environ.get("API_BRAIN_SUBAGENT") == "1":
            return {"decision": "allow"}

        # Never loop on continuation, non-idle background tasks, errors, or cancels
        if payload.get("continuationActive"):
            return {"decision": "allow"}
        if payload.get("terminationReason") != "NO_TOOL_CALL":
            return {"decision": "allow"}
        if not payload.get("fullyIdle", False):
            return {"decision": "allow"}

        cid = str(payload.get("conversationId") or "").strip()
        tp = str(payload.get("transcriptPath") or "").strip()

        # Skip subagents, swarm/workflow workers, and delegated CUA subagents (even when invoked by language_server)
        if is_child_or_worker_conversation(cid, transcript_path=tp):
            return {"decision": "allow"}

        ultra = read_ultra_transcript_usage(transcript_path=tp, conversation_id=cid)
        if not ultra.get("found"):
            return {"decision": "allow"}

        last_txt = ultra.get("last_assistant_text") or ""
        # Already printed a trailing unified usage footer? Allow immediately with zero extra turn!
        if has_trailing_usage_footer(last_txt):
            return {"decision": "allow"}

        stats = compute_turn_stats(conversation_id=cid, transcript_path=tp)
        footer = stats["footer"]
        return {
            "decision": "continue",
            "reason": (
                "Your reply omitted the mandatory end-of-turn usage footer. "
                "Output ONLY this exact line verbatim (do NOT repeat your previous answer or call any tools):\n"
                f"`{footer}`"
            ),
        }
    except Exception:
        return {"decision": "allow"}


def main() -> None:
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    out = evaluate_stop_hook(payload)
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
