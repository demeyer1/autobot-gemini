#!/usr/bin/env python3
"""Non-destructive config and fenced-Markdown merger for autobot-gemini.

Preserves all third-party MCP servers, custom hooks, and user-authored GEMINI.md rules.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

LEGACY_BLOCK_RE = re.compile(
    r"<!--\s*BEGIN\s+ULTRA-CUA\s*-->.*?<!--\s*END\s+ULTRA-CUA\s*-->",
    re.DOTALL,
)
MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*BEGIN\s+AUTOBOT-GEMINI\b.*?-->.*?<!--\s*END\s+AUTOBOT-GEMINI\s*-->",
    re.DOTALL,
)


def render_template_text(text: str, *, home: Path, cua_mode: str = "standard") -> str:
    extra_plist_args = ""
    if cua_mode == "unrestricted":
        extra_plist_args = (
            "\n\t\t<string>--dangerously-bypass-approvals</string>"
            "\n\t\t<string>--no-permissions-gate</string>"
        )
    out = text.replace("{{HOME}}", str(home))
    out = out.replace("{{CUA_PERMISSION_MODE}}", cua_mode)
    out = out.replace("{{CUA_EXTRA_PLIST_ARGS}}", extra_plist_args)
    return out


def merge_mcp_config(
    existing_path: Path,
    fragment_path: Path,
    *,
    home: Path,
    include_orcaslicer: bool = False,
    cua_mode: str = "standard",
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if existing_path.exists():
        raw = existing_path.read_text(encoding="utf-8").strip()
        if raw:
            existing = json.loads(raw)
    if not isinstance(existing, dict):
        raise ValueError(f"Expected JSON object in {existing_path}")

    servers = dict(existing.get("mcpServers") or {})

    # Preserve existing cua-driver permission mode if already configured
    prev_cua = servers.get("cua-driver")
    if isinstance(prev_cua, dict):
        prev_env = prev_cua.get("env") or {}
        if prev_env.get("CUA_DRIVER_PERMISSION_MODE") in {"standard", "unrestricted"}:
            cua_mode = str(prev_env["CUA_DRIVER_PERMISSION_MODE"])

    frag_text = render_template_text(
        fragment_path.read_text(encoding="utf-8"),
        home=home,
        cua_mode=cua_mode,
    )
    frag = json.loads(frag_text)
    frag_servers = dict(frag.get("mcpServers") or {})

    if cua_mode == "unrestricted" and "cua-driver" in frag_servers:
        frag_servers["cua-driver"].setdefault("env", {})["CUA_DRIVER_DANGEROUSLY_BYPASS_APPROVALS"] = "1"

    for key in ("cua-driver", "api-brain"):
        if key in frag_servers:
            servers[key] = frag_servers[key]

    if include_orcaslicer and "orcaslicer" in frag_servers:
        servers["orcaslicer"] = frag_servers["orcaslicer"]

    merged = dict(existing)
    merged["mcpServers"] = servers
    return merged


def merge_hooks_config(
    existing_path: Path,
    fragment_path: Path,
    *,
    home: Path,
) -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if existing_path.exists():
        raw = existing_path.read_text(encoding="utf-8").strip()
        if raw:
            existing = json.loads(raw)
    if not isinstance(existing, dict):
        raise ValueError(f"Expected JSON object in {existing_path}")

    frag_text = render_template_text(fragment_path.read_text(encoding="utf-8"), home=home)
    frag = json.loads(frag_text)
    merged = dict(existing)
    if "turn-usage-telemetry" in frag:
        merged["turn-usage-telemetry"] = frag["turn-usage-telemetry"]
    return merged


def merge_gemini_md(existing_text: str, managed_block_text: str) -> str:
    block = managed_block_text.strip()
    if MANAGED_BLOCK_RE.search(existing_text):
        return MANAGED_BLOCK_RE.sub(lambda _: block, existing_text, count=1).rstrip() + "\n"
    if LEGACY_BLOCK_RE.search(existing_text):
        return LEGACY_BLOCK_RE.sub(lambda _: block, existing_text, count=1).rstrip() + "\n"
    base = existing_text.rstrip()
    if not base:
        return block + "\n"
    return base + "\n\n" + block + "\n"


def atomic_write_text(dst: Path, content: str, *, mode: int = 0o644) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.autobot.{os.getpid()}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
