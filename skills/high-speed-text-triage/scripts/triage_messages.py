#!/usr/bin/env python3
"""
High-speed interactive text message triage helper for macOS Messages.app.

Primary backend: cua-ax via cua-driver (zero TCC prompts, include_screenshot=false).
Optional fast path: read-only SQLite ~/Library/Messages/chat.db when Full Disk Access is granted.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_CUA_BIN = os.environ.get("CUA_DRIVER_BIN") or shutil.which("cua-driver") or str(Path.home() / ".local" / "bin" / "cua-driver")
DEFAULT_STATE_DIR = Path.home() / ".gemini" / "ultra-cua" / "text-triage"
DEFAULT_STATE_FILE = DEFAULT_STATE_DIR / "state.json"

MAX_STATE_BYTES = 1_000_000
MAX_CACHE_ENTRY_CHARS = 40_000
MAX_CACHE_TOTAL_BYTES = 160_000
DEFAULT_CACHE_TTL_SEC = 90
DEFAULT_CACHE_CAPACITY = 2
MAX_CACHE_CAPACITY = 4

FORBIDDEN_STATE_KEYS = {
    "body",
    "card",
    "contact",
    "draft",
    "message",
    "name",
    "phone",
    "preview",
    "recipient",
    "text",
}

AI_ATTRIBUTION_PATTERNS = [
    re.compile(r"\bas an ai\b", re.I),
    re.compile(r"\bi(?:'m| am) an ai\b", re.I),
    re.compile(r"\blarge language model\b", re.I),
    re.compile(r"\b(?:chatgpt|openai|claude|gemini|antigravity|llm)\b", re.I),
    re.compile(r"\bsent (?:by|via|from) (?:an? )?ai\b", re.I),
    re.compile(r"\bi hope this (?:message |email )?finds you well\b", re.I),
    re.compile(r"\bhope this helps!?\s*$", re.I),
    re.compile(r"\bhappy to help!?\s*$", re.I),
    re.compile(r"\blet me know if you have any (?:other )?questions", re.I),
]

OTP_OR_NOISE_PATTERNS = [
    re.compile(r"\b(?:verification|security|one[- ]time|auth(?:entication)?|login)\s+code\b", re.I),
    re.compile(r"\byour\s+(?:link\s+)?(?:otp|code|pin)\s+is\b", re.I),
    re.compile(r"\breply\s+stop\b|\bstop\s+to\s+unsub", re.I),
    re.compile(r"\bmsg\s*&\s*data\s*rates\b", re.I),
    re.compile(r"\balertbot:\s|\bstatement is ready\b", re.I),
    re.compile(r"\byour digest for\b", re.I),
    re.compile(r"\b(?:ups|fedex|usps|delivery)\s+(?:update|alert|notification)\b", re.I),
]

SHORTCODE_RE = re.compile(r"^\+?\d{4,7}$")
NODE_LINE_RE = re.compile(r"^(\s*)-\s+(?:\[(\d+)\]\s+)?(AX\w+)(.*)$")
TRAILING_TIME_RE = re.compile(
    r",\s*((?:Today|Yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"\d{1,2}:\d{2}\s*(?:AM|PM)|\d{1,2}/\d{1,2}/\d{2,4}))\s*$"
)
BUBBLE_TIME_RE = re.compile(r",\s*(\d{1,2}:\d{2}\s*(?:AM|PM)|Yesterday|Today|\d{1,2}/\d{1,2}/\d{2,4})\s*$")
TAPBACK_RE = re.compile(
    r",\s*((?:[^,]+?)\s+(?:loved|liked|disliked|laughed at|emphasized|questioned)\s+this)\s*$",
    re.I,
)
TIME_PARSE_RE = re.compile(
    r"^(?:(Today|Yesterday)\s+)?(\d{1,2}):(\d{2})\s*(AM|PM)$",
    re.I,
)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_ws(text: str) -> str:
    return re.sub(r"[ \t\u00a0\u202f]+", " ", text).strip()


class TriageError(RuntimeError):
    def __init__(self, code: str, message: str, detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


class CuaClient:
    """Thin subprocess wrapper over cua-driver CLI using background AX reads."""

    def __init__(self, bin_path: str = DEFAULT_CUA_BIN, session: str = "text-triage") -> None:
        self.bin_path = bin_path
        self.session = session

    def call(self, tool: str, args: Dict[str, Any], timeout: float = 15.0) -> Dict[str, Any]:
        payload = dict(args)
        if tool != "list_windows" or "session" in payload:
            payload.setdefault("session", self.session)
        cmd = [self.bin_path, "call", tool, json.dumps(payload, ensure_ascii=False)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise TriageError(
                "cua_call_failed",
                f"cua-driver {tool} failed: {proc.stderr.strip() or proc.stdout.strip()}",
                {"tool": tool, "returncode": proc.returncode},
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise TriageError(
                "cua_invalid_json",
                f"cua-driver {tool} returned non-JSON output",
                {"tool": tool, "error": str(exc)},
            ) from exc

    def find_messages_window(self, allow_launch: bool = True) -> Dict[str, Any]:
        res = self.call("list_windows", {"app": "Messages"})
        windows = [
            w for w in res.get("windows", [])
            if w.get("app_name") == "Messages" and w.get("layer") == 0
        ]
        if not windows and allow_launch:
            subprocess.run(["open", "-gj", "-a", "Messages"], check=False)
            time.sleep(0.8)
            res = self.call("list_windows", {"app": "Messages"})
            windows = [
                w for w in res.get("windows", [])
                if w.get("app_name") == "Messages" and w.get("layer") == 0
            ]
        if not windows:
            raise TriageError("messages_window_not_found", "No layer-0 Messages.app window is open.")
        # Prefer largest / frontmost Messages window
        windows.sort(
            key=lambda w: (
                bool(w.get("on_current_space")),
                (w.get("bounds", {}).get("width", 0) * w.get("bounds", {}).get("height", 0)),
                w.get("z_index") or 0,
            ),
            reverse=True,
        )
        return windows[0]

    def get_state(
        self,
        pid: int,
        window_id: int,
        *,
        tree_format: str = "markdown",
        max_elements: int = 800,
        timeout_ms: int = 2500,
    ) -> Dict[str, Any]:
        return self.call(
            "get_window_state",
            {
                "pid": pid,
                "window_id": window_id,
                "include_screenshot": False,
                "tree_format": tree_format,
                "max_elements": max_elements,
                "timeout_ms": timeout_ms,
                "session": self.session,
            },
        )


@dataclass
class AxNode:
    indent: int
    index: Optional[int]
    role: str
    raw_block: str


def split_ax_markdown_nodes(tree_markdown: str) -> List[AxNode]:
    """Split multi-line AX markdown tree into logical node blocks."""
    nodes: List[AxNode] = []
    cur_indent = 0
    cur_idx: Optional[int] = None
    cur_role: Optional[str] = None
    cur_lines: List[str] = []

    def flush() -> None:
        if cur_role is not None:
            nodes.append(AxNode(cur_indent, cur_idx, cur_role, "\n".join(cur_lines)))

    for line in tree_markdown.splitlines():
        m = NODE_LINE_RE.match(line)
        if m:
            flush()
            cur_indent = len(m.group(1))
            cur_idx = int(m.group(2)) if m.group(2) is not None else None
            cur_role = m.group(3)
            cur_lines = [m.group(4)]
        elif cur_role is not None:
            # Stop appending if trailing warning or empty line outside node
            if line.startswith("⚠️") or line.startswith("Invalidated "):
                flush()
                cur_role = None
                cur_lines = []
            else:
                cur_lines.append(line)
    flush()
    return nodes


def _tree_text(state: Dict[str, Any]) -> str:
    return state.get("tree_markdown") or state.get("text") or ""


def extract_paren_and_meta(raw_block: str) -> Tuple[Optional[str], str, Dict[str, str]]:
    """Extract optional `= "val"`, parenthesized `(desc)`, and `[key=val ...]` metadata."""
    rest = raw_block.rstrip()
    meta_str = ""
    meta_m = re.search(r"\s\[((?:id=|help=|actions=|enabled=|selected=)[\s\S]*)\]$", rest)
    if meta_m:
        meta_str = meta_m.group(1)
        rest = rest[: meta_m.start()]

    eq_val: Optional[str] = None
    eq_m = re.match(r'^\s*=\s*"((?:[^"\\]|\\.)*)"\s*(.*)$', rest, re.S)
    if eq_m:
        eq_val = eq_m.group(1)
        rest = eq_m.group(2)

    desc = ""
    rest_s = rest.strip()
    if rest_s.startswith("(") and rest_s.endswith(")"):
        desc = rest_s[1:-1]
    elif rest_s.startswith('"') and rest_s.endswith('"'):
        desc = rest_s[1:-1]
    elif "(" in rest_s and rest_s.endswith(")"):
        desc = rest_s[rest_s.find("(") + 1 : -1]

    meta: Dict[str, str] = {}
    if meta_str:
        id_m = re.search(r"\bid=([^\s\]]+)", meta_str)
        if id_m:
            meta["id"] = id_m.group(1)
        help_m = re.search(r'\bhelp="([^"]*)"', meta_str)
        if help_m:
            meta["help"] = help_m.group(1)
        act_m = re.search(r"actions=\[(.*)\]$", meta_str, re.S)
        if act_m:
            meta["actions"] = act_m.group(1)
    return eq_val, desc, meta


def classify_conversation(title: str, preview: str, muted: bool, is_group: bool) -> str:
    if is_group:
        return "group"
    t_clean = normalize_ws(title)
    if SHORTCODE_RE.match(t_clean):
        return "otp_or_automated"
    combined = f"{t_clean}\n{preview}"
    if any(p.search(combined) for p in OTP_OR_NOISE_PATTERNS):
        return "otp_or_automated"
    if muted and (t_clean.startswith("+") or re.match(r"^[\d\s()+.-]+$", t_clean)):
        return "otp_or_automated"
    return "human_1on1"


def infer_group_title(title: str, preview: str) -> bool:
    t = normalize_ws(title)
    if " & " in t or t.count(",") >= 1:
        return True
    if re.search(r"\([A-Z]{2,4}(?:,\s*[A-Z]{2,4})+\)", t):
        return True
    if preview.lower().startswith("to ") and "&" in t:
        return True
    return False


def parse_sidebar_conversations(tree_markdown: str, snapshot_id: str) -> Dict[str, Any]:
    """Parse search field state and sidebar conversation rows without clicking any row."""
    nodes = split_ax_markdown_nodes(tree_markdown)
    search_info: Dict[str, Any] = {"query": "", "has_clear_button": False, "search_token": None, "clear_token": None}
    conversations: List[Dict[str, Any]] = []
    search_results: List[str] = []

    in_conversations = False
    in_search_results = False
    conv_indent = -1
    sr_indent = -1

    for node in nodes:
        eq_val, desc, meta = extract_paren_and_meta(node.raw_block)
        if node.role == "AXTextField" and (desc == "Search" or eq_val == "Search" or node.index == 1):
            # Search field is at the top of Messages sidebar
            if meta.get("id") != "messageBodyField" and desc != "Message":
                search_info["search_token"] = f"{snapshot_id}:{node.index}" if node.index is not None else None
                raw_q = eq_val if eq_val is not None else ""
                search_info["query"] = "" if raw_q == "Search" and desc == "Search" else raw_q
                continue
        if node.role == "AXButton" and desc == "Clear text":
            search_info["has_clear_button"] = True
            search_info["clear_token"] = f"{snapshot_id}:{node.index}" if node.index is not None else None
            continue

        if node.role == "AXGroup" and desc == "Conversations":
            in_conversations = True
            in_search_results = False
            conv_indent = node.indent
            continue
        if node.role == "AXGroup" and desc == "Search results":
            in_search_results = True
            in_conversations = False
            sr_indent = node.indent
            continue

        if in_conversations:
            if node.indent <= conv_indent or node.role in ("AXSplitter", "AXTextField"):
                in_conversations = False
            elif node.role == "AXStaticText" and desc:
                conversations.append(_parse_sidebar_row(node.index, snapshot_id, desc, meta.get("actions", "")))
                continue

        if in_search_results:
            if node.indent <= sr_indent or node.role in ("AXSplitter", "AXTextField"):
                in_search_results = False
            elif node.role == "AXStaticText" and desc and desc != "Messages":
                search_results.append(desc)

    return {
        "search": search_info,
        "conversations": conversations,
        "search_results_count": len(search_results),
    }


def _parse_sidebar_row(
    index: Optional[int],
    snapshot_id: str,
    desc: str,
    actions: str,
) -> Dict[str, Any]:
    actions_l = actions.lower()
    unread = ("name:mark as read" in actions_l) or (", unread," in desc.lower()) or desc.lower().endswith(", unread")
    pinned = ("name:unpin" in actions_l) or desc.endswith(", Pinned") or (", pinned," in desc.lower())
    muted = ("name:hide alerts, on" in actions_l) or (", muted," in desc.lower())

    timestamp = ""
    body_part = desc
    tm = TRAILING_TIME_RE.search(desc)
    if tm:
        timestamp = normalize_ws(tm.group(1))
        body_part = desc[: tm.start()]

    # Extract exact title before flags or by matching `name:pin <title>` action length
    title = ""
    preview = ""

    flag_m = re.search(r",\s*(?:Muted,\s*)?(?:Unread|Pinned)(?:,\s*(.*))?$", body_part, re.S)
    pin_m = re.search(r"name:pin\s+([^\n]+?)\ntarget:", actions, re.I)

    if flag_m and (
        body_part.endswith(", Pinned")
        or ", Unread," in body_part
        or ", Muted, Unread," in body_part
        or body_part.endswith(", Unread")
    ):
        # Split strictly at the earliest Muted/Unread/Pinned marker
        marker_m = re.search(r",\s*(?:Muted(?:\s*,\s*Unread)?|Unread|Pinned)(?:,\s*|\s*$)", body_part)
        if marker_m:
            title = normalize_ws(body_part[: marker_m.start()])
            preview = body_part[marker_m.end() :].strip()
    elif pin_m:
        pin_name = normalize_ws(pin_m.group(1))
        # Match same prefix case-insensitively on normalized body_part
        norm_body = normalize_ws(body_part)
        if norm_body.lower().startswith(pin_name.lower()):
            title = norm_body[: len(pin_name)]
            rem = norm_body[len(pin_name) :]
            preview = rem.lstrip(", ").strip()
        else:
            parts = body_part.split(",", 1)
            title = normalize_ws(parts[0])
            preview = parts[1].strip() if len(parts) > 1 else ""
    else:
        parts = body_part.split(",", 1)
        title = normalize_ws(parts[0])
        preview = parts[1].strip() if len(parts) > 1 else ""

    is_group = infer_group_title(title, preview)
    category = classify_conversation(title, preview, muted, is_group)
    participants_sha = sha256_hex(f"title:{title.lower()}")
    thread_sha = sha256_hex(f"thread:{title.lower()}")
    latest_msg_sha = sha256_hex(f"{title}|{timestamp}|{preview}")

    return {
        "index": index,
        "element_token": f"{snapshot_id}:{index}" if index is not None else None,
        "title": title,
        "unread": unread,
        "pinned": pinned,
        "muted": muted,
        "timestamp": timestamp,
        "preview": preview,
        "kind": "group" if is_group else "direct",
        "category": category,
        "has_attachment": preview.startswith("Attachment:") or "Attachment:" in preview,
        "thread_sha256": thread_sha,
        "participants_sha256": participants_sha,
        "latest_msg_sha256": latest_msg_sha,
    }


def parse_bubble_time_minutes(time_label: str) -> Optional[int]:
    """Parse same-day / Yesterday HH:MM AM/PM timestamps into comparable minutes."""
    if not time_label:
        return None
    norm = normalize_ws(time_label)
    m = TIME_PARSE_RE.match(norm)
    if not m:
        return None
    day_word, hh_s, mm_s, ampm = m.groups()
    hh = int(hh_s) % 12
    if ampm.upper() == "PM":
        hh += 12
    day_offset = -1440 if (day_word and day_word.lower() == "yesterday") else 0
    return day_offset + hh * 60 + int(mm_s)


def parse_messages_transcript(tree_markdown: str, window_title: str = "") -> Dict[str, Any]:
    """Parse the currently open Messages conversation pane from AX markdown."""
    nodes = split_ax_markdown_nodes(tree_markdown)
    in_messages = False
    msg_indent = -1

    service = "unknown"
    header_title = window_title
    recipient_help = ""
    composer_value = ""
    composer_token: Optional[str] = None
    has_unsent_draft = False
    current_date_heading = ""
    current_sender_heading = ""
    unread_divider_seen = False

    events: List[Dict[str, Any]] = []
    seen_bubbles: set[Tuple[str, str, str]] = set()

    for node in nodes:
        eq_val, desc, meta = extract_paren_and_meta(node.raw_block)
        if node.role == "AXWindow" and node.raw_block.strip().startswith('"'):
            m_win = re.match(r'^"((?:[^"\\]|\\.)*)"', node.raw_block.strip())
            if m_win:
                header_title = m_win.group(1)

        if node.role == "AXPopUpButton" and desc and not in_messages:
            header_title = desc

        if node.role == "AXTextField" and meta.get("id") == "messageBodyField":
            in_messages = False
            recipient_help = meta.get("help", "")
            composer_value = eq_val or ""
            composer_token = f"{node.index}" if node.index is not None else None
            has_unsent_draft = composer_value not in ("", "iMessage", "Text Message", "SMS", "RCS", "Message")
            if service == "unknown" and composer_value in ("iMessage", "Text Message", "SMS", "RCS"):
                service = "sms" if composer_value in ("Text Message", "SMS") else composer_value.lower()
            continue

        if node.role == "AXGroup" and desc == "Messages":
            in_messages = True
            msg_indent = node.indent
            continue

        if not in_messages:
            continue

        if node.indent <= msg_indent:
            in_messages = False
            continue

        if node.role == "AXHeading" and desc:
            clean = normalize_ws(desc)
            if clean.lower() in ("imessage", "text message", "sms", "rcs"):
                service = "sms" if clean.lower() == "text message" else clean.lower()
            elif "unread" in clean.lower():
                unread_divider_seen = True
                events.append({"type": "unread_divider", "label": clean})
            elif re.search(r"\b\d{1,2}:\d{2}\s*(?:AM|PM)\b", clean) or clean in ("Today", "Yesterday"):
                current_date_heading = clean
                events.append({"type": "time_heading", "label": clean})
            else:
                current_sender_heading = clean
            continue

        if node.role == "AXButton" and desc:
            if desc in ("Edited", "Not Delivered"):
                events.append({"type": "status_marker", "label": desc})
            else:
                events.append({"type": "system_event", "label": desc})
            continue

        if node.role == "AXGroup" and desc:
            bubble = _parse_message_bubble(desc, current_sender_heading, current_date_heading)
            key = (bubble["sender"], bubble["text"], bubble["time"])
            if key not in seen_bubbles:
                seen_bubbles.add(key)
                events.append(bubble)

    bubbles = [e for e in events if e.get("type") == "message"]
    aliases = _extract_participant_aliases(bubbles)

    # Apply practical 30-min / sent-bubble / unread-divider boundary rule
    latest_run: List[Dict[str, Any]] = []
    if unread_divider_seen:
        after_div = False
        for ev in events:
            if ev.get("type") == "unread_divider":
                after_div = True
                latest_run = []
            elif after_div and ev.get("type") == "message":
                latest_run.append(ev)
        scope = "unread"
    else:
        scope = "latest"
        # Walk backwards: skip trailing outbound bubbles only as boundary if incoming follows,
        # otherwise include preceding incoming run bounded by outbound or >30 min gap.
        idx = len(bubbles) - 1
        while idx >= 0 and bubbles[idx]["is_outbound"]:
            idx -= 1
        prev_mins: Optional[int] = None
        while idx >= 0:
            b = bubbles[idx]
            if b["is_outbound"]:
                break
            cur_mins = parse_bubble_time_minutes(b.get("time_for_gap") or b.get("time", ""))
            if prev_mins is not None and cur_mins is not None and (prev_mins - cur_mins) > 30:
                break
            latest_run.append(b)
            prev_mins = cur_mins
            idx -= 1
        latest_run.reverse()

    active_title = recipient_help or header_title
    delivery_failed = any(e.get("type") == "status_marker" and e.get("label") == "Not Delivered" for e in events)
    return {
        "title": active_title,
        "header_title": header_title,
        "recipient_help": recipient_help,
        "service": service,
        "scope": scope,
        "has_unsent_draft": has_unsent_draft,
        "composer_value": composer_value,
        "composer_index": composer_token,
        "delivery_failed": delivery_failed,
        "participant_aliases": aliases,
        "messages": bubbles,
        "latest_run": latest_run,
        "system_events": [e["label"] for e in events if e.get("type") == "system_event"],
        "thread_sha256": sha256_hex(f"thread:{active_title.lower()}"),
        "participants_sha256": sha256_hex(f"title:{active_title.lower()}"),
    }


def _parse_message_bubble(desc: str, fallback_sender: str, date_heading: str) -> Dict[str, Any]:
    raw = desc.strip()
    time_str = ""
    tm = BUBBLE_TIME_RE.search(raw)
    if tm:
        time_str = normalize_ws(tm.group(1))
        raw = raw[: tm.start()].strip()

    tapback = None
    tp = TAPBACK_RE.search(raw)
    if tp:
        tapback = normalize_ws(tp.group(1))
        raw = raw[: tp.start()].strip()

    sender = fallback_sender or "Unknown"
    text = raw
    is_outbound = False

    if raw.startswith("Your iMessage, ") or raw.startswith("Your SMS, ") or raw.startswith("You, "):
        is_outbound = True
        sender = "You"
        text = raw.split(",", 1)[1].strip()
    elif fallback_sender and raw.startswith(fallback_sender + ", "):
        sender = fallback_sender
        text = raw[len(fallback_sender) + 2 :].strip()
    elif "," in raw:
        cand, rest = raw.split(",", 1)
        cand_clean = normalize_ws(cand)
        if len(cand_clean) <= 48 and (
            cand_clean == fallback_sender
            or cand_clean.startswith("+")
            or re.match(r"^[A-Z][A-Za-z0-9 ._-]{1,40}$", cand_clean)
        ):
            sender = cand_clean
            text = rest.strip()

    day_prefix = ""
    if "Yesterday" in date_heading and not time_str.startswith("Yesterday"):
        day_prefix = "Yesterday "
    return {
        "type": "message",
        "sender": sender,
        "text": text,
        "time": time_str,
        "time_for_gap": f"{day_prefix}{time_str}".strip(),
        "tapback": tapback,
        "is_outbound": is_outbound,
        "has_attachment": "attachment" in text.lower() or text == "￼",
    }


def _extract_participant_aliases(bubbles: List[Dict[str, Any]]) -> Dict[str, str]:
    """Identify speaker names announced inside group texts (without requiring Contacts FDA)."""
    aliases: Dict[str, str] = {}
    for b in bubbles:
        sender = b.get("sender", "")
        text = b.get("text", "")
        if sender.startswith("+") or re.match(r"^\+?\d[\d\s()-]{6,}$", sender):
            m1 = re.search(r"\bthis is ([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)\b", text, re.I)
            m2 = re.match(r"^([A-Z][A-Za-z]+\s+[A-Z][A-Za-z]+)\s*\([^)]*number[^)]*\)", text, re.I)
            if m2:
                aliases[sender] = m2.group(1).strip()
            elif m1:
                aliases[sender] = m1.group(1).strip()
        m3 = re.search(
            r"\b([A-Z][A-Za-z]+)\b[^.]{0,60}?\bphone\s*#?\s*is[:\s]+(\+?[\d()\s-]{7,})",
            text,
            re.I,
        )
        if m3:
            digits = re.sub(r"\D", "", m3.group(2))
            if len(digits) >= 7:
                aliases[digits[-10:]] = m3.group(1).strip()
    # Map normalized last-10-digit keys onto matching phone senders
    for b in bubbles:
        sender = b.get("sender", "")
        digits = re.sub(r"\D", "", sender)[-10:]
        if digits in aliases and sender not in aliases:
            aliases[sender] = aliases[digits]
    return {k: v for k, v in aliases.items() if k.startswith("+") or not k.isdigit()}


def decode_attributed_body(blob: Optional[bytes]) -> str:
    """Extract UTF-8 message string from macOS typedstream NSAttributedString blobs."""
    if not blob:
        return ""
    if b"NSString" not in blob and b"NSMutableString" not in blob:
        return ""
    for marker in (b"NSString", b"NSMutableString"):
        pos = blob.find(marker)
        if pos == -1:
            continue
        sub = blob[pos + len(marker) :]
        plus_idx = sub.find(b"+")
        if plus_idx == -1 or plus_idx > 24:
            continue
        length_byte = sub[plus_idx + 1]
        start = plus_idx + 2
        if length_byte == 0x81 and len(sub) >= start + 2:
            length = int.from_bytes(sub[start : start + 2], "little")
            start += 2
        elif length_byte == 0x82 and len(sub) >= start + 4:
            length = int.from_bytes(sub[start : start + 4], "little")
            start += 4
        else:
            length = length_byte
        if 0 < length <= len(sub) - start:
            try:
                return sub[start : start + length].decode("utf-8", errors="replace").strip()
            except Exception:
                pass
    return ""


def sqlite_available() -> bool:
    return os.access(Path.home() / "Library" / "Messages" / "chat.db", os.R_OK)


def read_sqlite_scan(limit: int = 15, include_noise: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Optional read-only SQLite acceleration if Full Disk Access is granted."""
    db_path = Path.home() / "Library" / "Messages" / "chat.db"
    if not os.access(db_path, os.R_OK):
        return None
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        cur = conn.cursor()
        rows = cur.execute(
            """
            SELECT
                c.ROWID,
                COALESCE(NULLIF(c.display_name, ''), c.chat_identifier) AS title,
                c.service_name,
                c.style,
                MAX(m.date) AS last_date,
                SUM(CASE WHEN m.is_read = 0 AND m.is_from_me = 0 THEN 1 ELSE 0 END) AS unread_count
            FROM chat c
            JOIN chat_message_join cmj ON cmj.chat_id = c.ROWID
            JOIN message m ON m.ROWID = cmj.message_id
            GROUP BY c.ROWID
            ORDER BY last_date DESC
            LIMIT ?
            """,
            (max(limit * 3, 30),),
        ).fetchall()
        items: List[Dict[str, Any]] = []
        for rowid, title, service_name, style, last_date, unread_count in rows:
            msg_row = cur.execute(
                """
                SELECT m.text, m.attributedBody
                FROM message m
                JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
                WHERE cmj.chat_id = ?
                ORDER BY m.date DESC
                LIMIT 1
                """,
                (rowid,),
            ).fetchone()
            preview = ""
            if msg_row:
                preview = (msg_row[0] or decode_attributed_body(msg_row[1]) or "").strip()
            is_group = (style == 43) or infer_group_title(title, preview)
            cat = classify_conversation(title, preview, False, is_group)
            if not include_noise and cat == "otp_or_automated":
                continue
            items.append(
                {
                    "title": title,
                    "service": (service_name or "imessage").lower(),
                    "unread": bool(unread_count and unread_count > 0),
                    "pinned": False,
                    "muted": False,
                    "timestamp": str(last_date or ""),
                    "preview": preview[:160],
                    "kind": "group" if is_group else "direct",
                    "category": cat,
                    "thread_sha256": sha256_hex(f"thread:{title.lower()}"),
                    "participants_sha256": sha256_hex(f"title:{title.lower()}"),
                    "latest_msg_sha256": sha256_hex(f"{title}|{last_date}|{preview}"),
                }
            )
            if len(items) >= limit:
                break
        return items
    finally:
        conn.close()


def _assert_body_free(obj: Any, path: str = "root") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in FORBIDDEN_STATE_KEYS:
                raise TriageError("state_body_leak", f"Forbidden key '{k}' in state at {path}")
            _assert_body_free(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _assert_body_free(v, f"{path}[{i}]")


class StateStore:
    """Private body-free atomic JSON manifest with fcntl locking (mode 0600/0700)."""

    def __init__(self, path: Path = DEFAULT_STATE_FILE) -> None:
        self.path = path
        self.lock_path = path.with_suffix(".lock")

    def _ensure_private_dir(self) -> None:
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True)
        os.chmod(parent, 0o700)

    def _validate_regular(self, p: Path) -> None:
        if p.exists():
            st = os.lstat(p)
            if os.path.islink(p) or st.st_nlink > 1:
                raise TriageError("unsafe_state_file", f"Refusing symlink/hardlinked file: {p}")
            if st.st_size > MAX_STATE_BYTES:
                raise TriageError("state_too_large", f"State file exceeds {MAX_STATE_BYTES} bytes")

    def load(self) -> Dict[str, Any]:
        if not self.path.exists():
            return {"schema_version": 1, "body_free": True, "updated_at": None, "threads": {}, "operations": []}
        self._validate_regular(self.path)
        raw = self.path.read_text(encoding="utf-8")
        data = json.loads(raw)
        _assert_body_free(data)
        return data

    def save(self, data: Dict[str, Any]) -> None:
        self._ensure_private_dir()
        _assert_body_free(data)
        data["schema_version"] = 1
        data["body_free"] = True
        data["updated_at"] = dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")
        serialized = json.dumps(data, indent=2, sort_keys=True) + "\n"
        if len(serialized.encode("utf-8")) > MAX_STATE_BYTES:
            raise TriageError("state_too_large", "Serialized state exceeds 1,000,000 bytes")

        self._validate_regular(self.lock_path)
        fd_lock = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.chmod(self.lock_path, 0o600)
            fcntl.flock(fd_lock, fcntl.LOCK_EX)
            self._validate_regular(self.path)
            fd_tmp, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(self.path.parent))
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd_tmp, "w", encoding="utf-8") as fh:
                    fh.write(serialized)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, self.path)
                os.chmod(self.path, 0o600)
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
        finally:
            fcntl.flock(fd_lock, fcntl.LOCK_UN)
            os.close(fd_lock)


class ReadAheadCache:
    """Volatile bounded successor cache (90s TTL, 40k/entry, 160k total, never auto-renewed)."""

    def __init__(self, capacity: int = DEFAULT_CACHE_CAPACITY, ttl_sec: int = DEFAULT_CACHE_TTL_SEC) -> None:
        self.capacity = max(1, min(MAX_CACHE_CAPACITY, capacity))
        self.ttl_sec = ttl_sec
        self.entries: Dict[str, Dict[str, Any]] = {}

    def put(self, key: str, payload: Dict[str, Any], text: str, observed_at: Optional[float] = None) -> None:
        if len(text) > MAX_CACHE_ENTRY_CHARS:
            raise TriageError("cache_entry_too_large", "Cached text exceeds 40,000 characters")
        ts = observed_at if observed_at is not None else time.time()
        entry = {
            "key": key,
            "payload": payload,
            "text": text,
            "observed_at": ts,
            "bytes": len(text.encode("utf-8")),
        }
        self.entries[key] = entry
        while len(self.entries) > self.capacity or self.total_bytes() > MAX_CACHE_TOTAL_BYTES:
            oldest_key = min(self.entries.keys(), key=lambda k: self.entries[k]["observed_at"])
            del self.entries[oldest_key]

    def get(self, key: str, expected_msg_sha: Optional[str] = None, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        entry = self.entries.get(key)
        if not entry:
            return None
        cur_t = now if now is not None else time.time()
        if (cur_t - entry["observed_at"]) > self.ttl_sec:
            del self.entries[key]
            return None
        if expected_msg_sha and entry["payload"].get("latest_msg_sha256") != expected_msg_sha:
            return None
        return entry

    def total_bytes(self) -> int:
        return sum(e["bytes"] for e in self.entries.values())


def check_draft(
    body: str,
    target: str,
    active_recipient: Optional[str] = None,
    audience: str = "auto",
    now_local: Optional[dt.datetime] = None,
    exchange_underway: bool = False,
) -> Dict[str, Any]:
    """Validate draft text against safety, anti-attribution, natural voice, and target rules."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    stripped = body.strip()

    if not stripped:
        errors.append({"code": "empty_body", "detail": "Reply body cannot be empty."})

    if active_recipient is not None and normalize_ws(active_recipient) != normalize_ws(target):
        errors.append(
            {
                "code": "recipient_mismatch",
                "detail": f"Active recipient '{active_recipient}' does not match target '{target}'.",
            }
        )

    if "\u2014" in body or "—" in body:
        errors.append(
            {
                "code": "em_dash_prohibited",
                "detail": "Em dashes (—) are prohibited in drafted messages; use a comma, colon, or separate sentence.",
            }
        )

    for pat in AI_ATTRIBUTION_PATTERNS:
        if pat.search(body):
            errors.append(
                {
                    "code": "ai_attribution_detected",
                    "detail": f"Prohibited AI attribution or assistant boilerplate matched: {pat.pattern}",
                }
            )
            break

    if re.search(r"(^|\n)\s*#{1,6}\s+\S|```", body):
        errors.append(
            {
                "code": "markdown_formatting",
                "detail": "Markdown headings or fenced code blocks are inappropriate for SMS/iMessage replies.",
            }
        )

    if len(stripped) > 1600:
        warnings.append({"code": "long_sms", "detail": f"Draft length is {len(stripped)} chars; consider shortening."})

    cur_dt = now_local or dt.datetime.now()
    if (
        audience == "work-internal"
        and cur_dt.hour < 12
        and not exchange_underway
        and not re.match(r"^\s*good morning\b", stripped, re.I)
    ):
        warnings.append(
            {
                "code": "morning_greeting_hint",
                "detail": "First work-internal message before noon normally opens with 'Good morning' unless overridden.",
            }
        )

    return {
        "ok": len(errors) == 0,
        "target": target,
        "audience": audience,
        "char_count": len(stripped),
        "draft_sha256": sha256_hex(stripped),
        "errors": errors,
        "warnings": warnings,
    }


def _restore_search_filter(cua: CuaClient, pid: int, window_id: int, original_query: str) -> None:
    if not original_query:
        return
    st = cua.get_state(pid, window_id, tree_format="elements", max_elements=80)
    search_el = next(
        (
            e
            for e in st.get("elements", [])
            if e.get("role") == "AXTextField"
            and (e.get("subrole") == "AXSearchField" or e.get("label") == "Search")
        ),
        None,
    )
    if search_el:
        cua.call("set_value", {"element_token": search_el["element_token"], "value": original_query, "session": cua.session})
        time.sleep(0.2)


def run_scan(args: argparse.Namespace) -> Dict[str, Any]:
    t0 = time.monotonic()
    store = StateStore(Path(args.state_file))
    state = store.load()
    backend_pref = args.backend

    if backend_pref in ("auto", "sqlite") and sqlite_available():
        sqlite_items = read_sqlite_scan(limit=args.limit, include_noise=args.include_noise)
        if sqlite_items is not None:
            ranked = _filter_and_rank_queue(sqlite_items, state, args.view, args.include_noise, args.include_handled)
            suppressed_noise_unread = (
                0
                if args.include_noise
                else sum(1 for x in sqlite_items if x["unread"] and x["category"] == "otp_or_automated")
            )
            return {
                "ok": True,
                "backend": "sqlite",
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "total_discovered": len(sqlite_items),
                "unread_count": sum(1 for x in sqlite_items if x["unread"]),
                "suppressed_noise_unread_count": suppressed_noise_unread,
                "queue": ranked[: args.limit],
            }

    cua = CuaClient(bin_path=args.cua_bin)
    win = cua.find_messages_window(allow_launch=not args.no_launch)
    pid, window_id = win["pid"], win["window_id"]

    st0 = cua.get_state(pid, window_id, tree_format="markdown", max_elements=300)
    parsed0 = parse_sidebar_conversations(_tree_text(st0), st0.get("snapshot_id", ""))
    orig_search = parsed0["search"]["query"]
    orig_window_title = st0.get("window_title", win.get("title", ""))
    cleared_search = False

    try:
        if parsed0["search"]["has_clear_button"] or orig_search:
            clear_tok = parsed0["search"]["clear_token"]
            if clear_tok:
                cua.call("click", {"element_token": clear_tok, "session": cua.session})
                time.sleep(0.25)
                cleared_search = True
            elif parsed0["search"]["search_token"]:
                cua.call("set_value", {"element_token": parsed0["search"]["search_token"], "value": "", "session": cua.session})
                time.sleep(0.25)
                cleared_search = True
            st_side = cua.get_state(pid, window_id, tree_format="markdown", max_elements=300)
            parsed_side = parse_sidebar_conversations(_tree_text(st_side), st_side.get("snapshot_id", ""))
        else:
            parsed_side = parsed0

        raw_items = parsed_side["conversations"]
        ranked = _filter_and_rank_queue(raw_items, state, args.view, args.include_noise, args.include_handled)
    finally:
        if args.preserve_ui and cleared_search and orig_search:
            _restore_search_filter(cua, pid, window_id, orig_search)

    restored_state = None
    if args.preserve_ui and cleared_search and orig_search:
        st_post = cua.get_state(pid, window_id, tree_format="markdown", max_elements=60)
        parsed_post = parse_sidebar_conversations(_tree_text(st_post), st_post.get("snapshot_id", ""))
        restored_state = {
            "search_query": parsed_post["search"]["query"],
            "window_title": st_post.get("window_title", ""),
            "matches_original": (
                parsed_post["search"]["query"] == orig_search
                and st_post.get("window_title", "") == orig_window_title
            ),
        }

    suppressed_noise_unread = (
        0
        if args.include_noise
        else sum(1 for x in raw_items if x["unread"] and x["category"] == "otp_or_automated")
    )
    return {
        "ok": True,
        "backend": "cua-ax",
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "window": {"pid": pid, "window_id": window_id, "title": orig_window_title},
        "original_search_query": orig_search,
        "ui_restored": restored_state,
        "total_discovered": len(raw_items),
        "unread_count": sum(1 for x in raw_items if x["unread"]),
        "suppressed_noise_unread_count": suppressed_noise_unread,
        "queue": ranked[: args.limit],
    }


def _filter_and_rank_queue(
    items: List[Dict[str, Any]],
    state: Dict[str, Any],
    view: str,
    include_noise: bool,
    include_handled: bool,
) -> List[Dict[str, Any]]:
    now_iso = dt.datetime.now(dt.timezone.utc)
    threads_state = state.get("threads", {})
    out: List[Dict[str, Any]] = []

    for pos, item in enumerate(items):
        t_rec = threads_state.get(item["thread_sha256"])
        status = "new"
        if t_rec:
            # New incoming content reopens handled state
            if t_rec.get("watermark_msg_sha256") == item["latest_msg_sha256"]:
                st_val = t_rec.get("status", "new")
                if st_val == "snoozed" and t_rec.get("snooze_until"):
                    try:
                        if dt.datetime.fromisoformat(t_rec["snooze_until"]) <= now_iso:
                            st_val = "new"
                    except ValueError:
                        pass
                status = st_val

        if not include_handled and status in ("handled", "snoozed"):
            continue
        if view == "unread" and not item["unread"]:
            continue
        if not include_noise and item["category"] == "otp_or_automated":
            continue

        enriched = dict(item)
        enriched["triage_status"] = status
        enriched["observed_order"] = pos
        out.append(enriched)

    # Procedural ranking: newest unread human/group first (pinned read does not jump ahead of unread),
    # then remaining unread, then newest read human/group, then noise.
    def sort_key(it: Dict[str, Any]) -> Tuple[int, int, int]:
        unread_rank = 0 if it["unread"] else 1
        cat_rank = 0 if it["category"] in ("human_1on1", "group") else 1
        return (unread_rank, cat_rank, it["observed_order"])

    out.sort(key=sort_key)
    for i, it in enumerate(out, start=1):
        it["queue_rank"] = i
    return out


def run_thread(args: argparse.Namespace) -> Dict[str, Any]:
    t0 = time.monotonic()
    cua = CuaClient(bin_path=args.cua_bin)
    win = cua.find_messages_window(allow_launch=not args.no_launch)
    pid, window_id = win["pid"], win["window_id"]

    st = cua.get_state(pid, window_id, tree_format="markdown", max_elements=900)
    parsed_t = parse_messages_transcript(_tree_text(st), st.get("window_title", ""))

    if args.target and normalize_ws(args.target).lower() not in normalize_ws(parsed_t["title"]).lower():
        if not args.open_if_needed:
            raise TriageError(
                "target_not_currently_open",
                f"Active thread '{parsed_t['title']}' does not match '{args.target}'. Pass --open-if-needed to open it.",
            )
        # Clear search if present, locate row, click to open
        parsed_side = parse_sidebar_conversations(_tree_text(st), st.get("snapshot_id", ""))
        orig_search = parsed_side["search"]["query"]
        if parsed_side["search"]["has_clear_button"] and parsed_side["search"]["clear_token"]:
            cua.call("click", {"element_token": parsed_side["search"]["clear_token"], "session": cua.session})
            time.sleep(0.25)
            st = cua.get_state(pid, window_id, tree_format="markdown", max_elements=900)
            parsed_side = parse_sidebar_conversations(_tree_text(st), st.get("snapshot_id", ""))

        match = next(
            (c for c in parsed_side["conversations"] if args.target.lower() in c["title"].lower()),
            None,
        )
        if not match or not match["element_token"]:
            if args.preserve_ui and orig_search:
                _restore_search_filter(cua, pid, window_id, orig_search)
            raise TriageError("target_not_found", f"Conversation '{args.target}' not found in sidebar.")

        cua.call("click", {"element_token": match["element_token"], "session": cua.session})
        time.sleep(0.3)
        st = cua.get_state(pid, window_id, tree_format="markdown", max_elements=900)
        parsed_t = parse_messages_transcript(_tree_text(st), st.get("window_title", ""))

    return {
        "ok": True,
        "backend": "cua-ax",
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "thread": parsed_t,
    }


def run_draft_check(args: argparse.Namespace) -> Dict[str, Any]:
    active_recipient: Optional[str] = None
    cua: Optional[CuaClient] = None
    win: Optional[Dict[str, Any]] = None
    composer_token: Optional[str] = None
    has_unsent_draft = False

    if not args.offline:
        cua = CuaClient(bin_path=args.cua_bin)
        win = cua.find_messages_window(allow_launch=False)
        st = cua.get_state(win["pid"], win["window_id"], tree_format="markdown", max_elements=500)
        parsed = parse_messages_transcript(_tree_text(st), st.get("window_title", ""))
        active_recipient = parsed["recipient_help"] or parsed["title"]
        has_unsent_draft = parsed["has_unsent_draft"]
        if parsed["composer_index"] is not None:
            composer_token = f"{st['snapshot_id']}:{parsed['composer_index']}"

    res = check_draft(
        body=args.body,
        target=args.target,
        active_recipient=active_recipient,
        audience=args.audience,
        exchange_underway=args.exchange_underway,
    )
    res["active_recipient"] = active_recipient
    res["has_unsent_draft"] = has_unsent_draft

    if args.stage_in_ui:
        if not res["ok"]:
            raise TriageError("draft_check_failed", "Draft failed validation; refusing to stage.", res)
        if has_unsent_draft and not args.replace_draft:
            raise TriageError("existing_draft_present", "Composer already contains an unsent draft; pass --replace-draft to overwrite.")
        if not composer_token or not cua:
            raise TriageError("composer_not_found", "Could not locate messageBodyField in Messages.app.")
        cua.call("set_value", {"element_token": composer_token, "value": args.body, "session": cua.session})
        res["staged_in_ui"] = True

    return res


def run_send(args: argparse.Namespace) -> Dict[str, Any]:
    if not args.confirm_send:
        raise TriageError("confirm_send_required", "Refusing send without explicit --confirm-send flag.")

    cua = CuaClient(bin_path=args.cua_bin)
    win = cua.find_messages_window(allow_launch=False)
    pid, window_id = win["pid"], win["window_id"]

    st_before = cua.get_state(pid, window_id, tree_format="markdown", max_elements=800)
    parsed_before = parse_messages_transcript(_tree_text(st_before), st_before.get("window_title", ""))
    active_recipient = parsed_before["recipient_help"] or parsed_before["title"]

    validation = check_draft(
        body=args.body,
        target=args.target,
        active_recipient=active_recipient,
        audience=args.audience,
        exchange_underway=args.exchange_underway,
    )
    if not validation["ok"]:
        raise TriageError("draft_check_failed", "Pre-send validation failed; aborted.", validation)

    if parsed_before["has_unsent_draft"] and not args.replace_draft:
        raise TriageError("existing_draft_present", "Composer already holds an unrelated draft; refusing to overwrite.")

    composer_idx = parsed_before["composer_index"]
    if composer_idx is None:
        raise TriageError("composer_not_found", "Could not locate messageBodyField.")

    composer_token = f"{st_before['snapshot_id']}:{composer_idx}"
    prior_outbound_count = sum(1 for m in parsed_before["messages"] if m["is_outbound"] and m["text"] == args.body.strip())

    # Foreground native send for reliable delivery
    cua.call("bring_to_front", {"pid": pid, "window_id": window_id, "session": cua.session})
    cua.call("click", {"element_token": composer_token, "delivery_mode": "foreground", "session": cua.session})
    cua.call("type_text", {"element_token": composer_token, "text": args.body.strip(), "delivery_mode": "foreground", "session": cua.session})
    cua.call("press_key", {"element_token": composer_token, "key": "return", "delivery_mode": "foreground", "session": cua.session})
    time.sleep(0.6)

    st_after = cua.get_state(pid, window_id, tree_format="markdown", max_elements=800)
    parsed_after = parse_messages_transcript(_tree_text(st_after), st_after.get("window_title", ""))
    post_outbound_count = sum(1 for m in parsed_after["messages"] if m["is_outbound"] and m["text"] == args.body.strip())

    verified = (
        post_outbound_count == prior_outbound_count + 1
        and not parsed_after["has_unsent_draft"]
        and not parsed_after["delivery_failed"]
    )
    store = StateStore(Path(args.state_file))
    state = store.load()
    thread_sha = parsed_after["thread_sha256"]
    state["operations"].append(
        {
            "op_id": str(uuid.uuid4()),
            "thread_sha256": thread_sha,
            "operation": "send",
            "proof_state": "resolved" if verified else "ambiguous",
            "draft_sha256": validation["draft_sha256"],
            "attempt_count": 1,
            "verified_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        }
    )
    if verified:
        state["threads"][thread_sha] = {
            "thread_sha256": thread_sha,
            "participants_sha256": parsed_after["participants_sha256"],
            "service": parsed_after["service"],
            "kind": "group" if infer_group_title(active_recipient, "") else "direct",
            "status": "handled",
            "watermark_msg_sha256": validation["draft_sha256"],
            "snooze_until": None,
            "updated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        }
    store.save(state)
    return {
        "ok": verified,
        "verified": verified,
        "target": active_recipient,
        "composer_cleared": not parsed_after["has_unsent_draft"],
        "delivery_failed": parsed_after["delivery_failed"],
        "duplicate_detected": post_outbound_count > prior_outbound_count + 1,
    }


def run_mark(args: argparse.Namespace) -> Dict[str, Any]:
    store = StateStore(Path(args.state_file))
    state = store.load()
    thread_sha = sha256_hex(f"thread:{normalize_ws(args.target).lower()}")
    participants_sha = sha256_hex(f"title:{normalize_ws(args.target).lower()}")

    snooze_until = None
    if args.status == "snoozed":
        snooze_until = (
            dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=args.snooze_minutes)
        ).astimezone().isoformat(timespec="seconds")

    ui_action = None
    if args.status == "unread" and args.apply_ui:
        cua = CuaClient(bin_path=args.cua_bin)
        win = cua.find_messages_window(allow_launch=False)
        cua.call(
            "invoke_menu",
            {
                "pid": win["pid"],
                "window_id": win["window_id"],
                "path": ["Conversation", "Mark as Unread"],
                "session": cua.session,
            },
        )
        ui_action = "Conversation > Mark as Unread"

    state["threads"][thread_sha] = {
        "thread_sha256": thread_sha,
        "participants_sha256": participants_sha,
        "service": args.service,
        "kind": args.kind,
        "status": args.status,
        "watermark_msg_sha256": args.msg_sha256 or "",
        "snooze_until": snooze_until,
        "updated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    state["operations"].append(
        {
            "op_id": str(uuid.uuid4()),
            "thread_sha256": thread_sha,
            "operation": f"mark_{args.status}",
            "proof_state": "resolved",
            "draft_sha256": None,
            "attempt_count": 1,
            "verified_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
        }
    )
    store.save(state)
    return {
        "ok": True,
        "thread_sha256": thread_sha,
        "status": args.status,
        "snooze_until": snooze_until,
        "ui_action": ui_action,
    }


def run_self_test() -> Dict[str, Any]:
    """Deterministic self-test covering AX parsing, ranking, voice guards, cache, and state."""
    checks: List[Dict[str, Any]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append({"name": name, "passed": bool(cond), "detail": detail})
        if not cond:
            raise AssertionError(f"Self-test failed [{name}]: {detail}")

    sample_sidebar = """- [0] AXWindow "Acme Ops" [id=SceneWindow actions=[raise]]
  - [1] AXTextField = "Search" (Search) [actions=[press,cancel]]
  - AXGroup (Conversations)
    - [2] AXStaticText (5550100, Pinned) [actions=[press,cancel,name:unpin
target:0x0
selector:(null),name:mark as unread
target:0x0
selector:(null)]]
    - [3] AXStaticText (Jordan, Unread, Q3 = 120 units
Q4 = 145 units, 3:15 PM) [actions=[press,cancel,name:pin jordan
target:0x0
selector:(null),name:mark as read
target:0x0
selector:(null)]]
    - [4] AXStaticText (+1 (555) 010-9900, Muted, Unread, AlertBot: Your monthly statement is ready., 2:19 PM) [actions=[press,cancel,name:pin +1 (555) 010-9900
target:0x0
selector:(null),name:mark as read
target:0x0
selector:(null),name:hide alerts, on
target:0x0
selector:(null)]]
    - [5] AXStaticText (Bob,  Carol,  Dave,  Eve & Frank, Unread, Sounds great!, 11:56 AM) [actions=[press,cancel,name:pin bob, carol, dave, eve & frank
target:0x0
selector:(null),name:mark as read
target:0x0
selector:(null)]]
    - [6] AXStaticText (787473, Your verification code is: 123456., Yesterday) [actions=[press,cancel,name:pin 787473
target:0x0
selector:(null),name:mark as unread
target:0x0
selector:(null)]]
    - [7] AXStaticText (Maybe: Alex Example, See you tomorrow morning, 6:57 AM) [actions=[press,cancel,name:pin maybe: alex example
target:0x0
selector:(null),name:mark as unread
target:0x0
selector:(null)]]
  - AXSplitter
"""
    parsed = parse_sidebar_conversations(sample_sidebar, "s00000001")
    convs = parsed["conversations"]
    check("search_empty_placeholder", parsed["search"]["query"] == "" and not parsed["search"]["has_clear_button"])
    check("parsed_row_count", len(convs) == 6, f"got {len(convs)}")
    check("pinned_read_row", convs[0]["pinned"] and not convs[0]["unread"] and convs[0]["title"] == "5550100")
    check("multiline_unread_row", convs[1]["title"] == "Jordan" and convs[1]["unread"] and "Q4 = 145" in convs[1]["preview"])
    check("muted_bot_noise", convs[2]["muted"] and convs[2]["unread"] and convs[2]["category"] == "otp_or_automated")
    check("multi_comma_group", convs[3]["title"] == "Bob, Carol, Dave, Eve & Frank" and convs[3]["kind"] == "group" and convs[3]["unread"])
    check("otp_shortcode", convs[4]["category"] == "otp_or_automated")
    check("pin_prefix_with_colon", convs[5]["title"] == "Maybe: Alex Example" and not convs[5]["unread"])

    ranked = _filter_and_rank_queue(convs, {"threads": {}}, "both", include_noise=False, include_handled=False)
    check("noise_filtered", all(r["category"] != "otp_or_automated" for r in ranked))
    check("unread_human_before_pinned_read", ranked[0]["title"] == "Jordan" and ranked[1]["title"] == "Bob, Carol, Dave, Eve & Frank")

    sample_thread = """- [0] AXWindow "Test Group" [id=SceneWindow]
  - [10] AXPopUpButton (Test Group)
  - AXGroup (Messages)
    - [11] AXHeading (iMessage)
    - [12] AXHeading (Yesterday 8:26 AM)
    - [13] AXHeading (Alice Example)
    - AXGroup (Alice Example, Hi team!, 8:26 AM)
    - [15] AXHeading (+1 (555) 010-1001)
    - AXGroup (+1 (555) 010-1001, Sam Taylor (work cell number), 8:28 AM)
    - [18] AXHeading (Today 9:45 AM)
    - [19] AXHeading (+1 (555) 010-1002)
    - AXGroup (+1 (555) 010-1002, Hi! This is Riley!, Alice Example loved this, 9:46 AM)
  - [27] AXTextField = "iMessage" (Message) [id=messageBodyField help="Test Group"]
"""
    tr = parse_messages_transcript(sample_thread, "Test Group")
    check("thread_service", tr["service"] == "imessage")
    check("thread_aliases", tr["participant_aliases"].get("+1 (555) 010-1001") == "Sam Taylor" and tr["participant_aliases"].get("+1 (555) 010-1002") == "Riley")
    check("thread_tapback", tr["messages"][-1]["tapback"] == "Alice Example loved this")
    check("boundary_30min_gap", len(tr["latest_run"]) == 1 and tr["latest_run"][0]["text"] == "Hi! This is Riley!")

    # Guard checks
    good = check_draft("Sounds good, see you at 3.", "Jordan", active_recipient="Jordan", audience="personal")
    check("draft_clean_pass", good["ok"])
    em_dash = check_draft("Sounds good — see you at 3.", "Jordan", active_recipient="Jordan")
    check("em_dash_rejected", not em_dash["ok"] and any(e["code"] == "em_dash_prohibited" for e in em_dash["errors"]))
    ai_attr = check_draft("As an AI, I can confirm 3pm works.", "Jordan", active_recipient="Jordan")
    check("ai_attribution_rejected", not ai_attr["ok"] and any(e["code"] == "ai_attribution_detected" for e in ai_attr["errors"]))
    mismatch = check_draft("On my way.", "Jordan", active_recipient="Alice Example")
    check("recipient_mismatch_rejected", not mismatch["ok"] and any(e["code"] == "recipient_mismatch" for e in mismatch["errors"]))

    # AttributedBody decoder check
    blob = b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+\x0cHello World!\x86"
    check("attributed_body_decode", decode_attributed_body(blob) == "Hello World!")

    # Cache TTL + non-renewal check
    cache = ReadAheadCache(capacity=2, ttl_sec=90)
    cache.put("k1", {"latest_msg_sha256": "h1"}, "hello", observed_at=1000.0)
    check("cache_hit_fresh", cache.get("k1", "h1", now=1050.0) is not None)
    check("cache_miss_expired", cache.get("k1", "h1", now=1091.0) is None)

    # Body-free StateStore round-trip + forbidden key check
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "state.json"
        store = StateStore(sf)
        st_data = store.load()
        st_data["threads"]["abc"] = {"status": "handled", "thread_sha256": "a" * 64}
        store.save(st_data)
        reloaded = store.load()
        check("state_roundtrip", reloaded["threads"]["abc"]["status"] == "handled" and (os.stat(sf).st_mode & 0o777) == 0o600)
        leak_blocked = False
        try:
            store.save({"threads": {"x": {"body": "secret text"}}})
        except TriageError as exc:
            leak_blocked = exc.code == "state_body_leak"
        check("state_body_free_enforced", leak_blocked)

    return {"ok": True, "passed": len(checks), "total": len(checks), "checks": checks}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="High-speed text message triage helper for Messages.app")
    p.add_argument("--cua-bin", default=DEFAULT_CUA_BIN)
    p.add_argument("--state-file", default=str(DEFAULT_STATE_FILE))
    sub = p.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan Messages queue without clicking unread threads")
    p_scan.add_argument("--backend", choices=["auto", "cua-ax", "sqlite"], default="auto")
    p_scan.add_argument("--view", choices=["unread", "all", "both"], default="both")
    p_scan.add_argument("--limit", type=int, default=15)
    p_scan.add_argument("--include-noise", action="store_true")
    p_scan.add_argument("--include-handled", action="store_true")
    p_scan.add_argument("--preserve-ui", action="store_true")
    p_scan.add_argument("--no-launch", action="store_true")
    p_scan.add_argument("--json", action="store_true")

    p_thread = sub.add_parser("thread", help="Read complete rendered Messages transcript")
    p_thread.add_argument("--target", default="")
    p_thread.add_argument("--open-if-needed", action="store_true")
    p_thread.add_argument("--preserve-ui", action="store_true")
    p_thread.add_argument("--no-launch", action="store_true")
    p_thread.add_argument("--json", action="store_true")

    p_draft = sub.add_parser("draft-check", help="Validate reply draft against voice and safety rules")
    p_draft.add_argument("--target", required=True)
    p_draft.add_argument("--body", required=True)
    p_draft.add_argument("--audience", choices=["auto", "work-internal", "work-external", "personal"], default="auto")
    p_draft.add_argument("--exchange-underway", action="store_true")
    p_draft.add_argument("--stage-in-ui", action="store_true")
    p_draft.add_argument("--replace-draft", action="store_true")
    p_draft.add_argument("--dry-run", action="store_true")
    p_draft.add_argument("--offline", action="store_true")
    p_draft.add_argument("--json", action="store_true")

    p_send = sub.add_parser("send", help="Send verified reply in foreground Messages UI")
    p_send.add_argument("--target", required=True)
    p_send.add_argument("--body", required=True)
    p_send.add_argument("--audience", choices=["auto", "work-internal", "work-external", "personal"], default="auto")
    p_send.add_argument("--exchange-underway", action="store_true")
    p_send.add_argument("--replace-draft", action="store_true")
    p_send.add_argument("--confirm-send", action="store_true")
    p_send.add_argument("--json", action="store_true")

    p_mark = sub.add_parser("mark", help="Persist body-free triage state or mark unread in UI")
    p_mark.add_argument("--target", required=True)
    p_mark.add_argument("--status", choices=["handled", "skipped", "snoozed", "unread"], required=True)
    p_mark.add_argument("--snooze-minutes", type=int, default=60)
    p_mark.add_argument("--service", default="imessage")
    p_mark.add_argument("--kind", choices=["direct", "group"], default="direct")
    p_mark.add_argument("--msg-sha256", default="")
    p_mark.add_argument("--apply-ui", action="store_true")
    p_mark.add_argument("--json", action="store_true")

    p_test = sub.add_parser("self-test", help="Run deterministic unit self-tests")
    p_test.add_argument("--json", action="store_true")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.cmd == "scan":
            out = run_scan(args)
        elif args.cmd == "thread":
            out = run_thread(args)
        elif args.cmd == "draft-check":
            out = run_draft_check(args)
        elif args.cmd == "send":
            out = run_send(args)
        elif args.cmd == "mark":
            out = run_mark(args)
        elif args.cmd == "self-test":
            out = run_self_test()
        else:
            raise TriageError("unknown_command", f"Unsupported command: {args.cmd}")
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("ok", True) else 1
    except TriageError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "message": exc.message, "detail": exc.detail}, indent=2, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
