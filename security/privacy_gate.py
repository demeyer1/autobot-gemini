#!/usr/bin/env python3
"""Public Tier-3A Fail-Closed Privacy, Secret & Structural Security Gate.

Zero personal or proprietary strings belong in this public file.
Owner-specific private denylists live outside the repository and run as Tier 3B
during local release publishing.

Usage:
  python3 security/privacy_gate.py --root .
  python3 security/privacy_gate.py --root . --git-history
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable

MAX_TEXT_FILE_BYTES = 262_144  # 256 KB
MAX_BINARY_ASSET_BYTES = 1_500_000  # 1.5 MB for allowlisted visual assets (PNG/GIF)

ALLOWED_BINARY_SUFFIXES = {".png", ".gif"}
ALLOWED_BINARY_PREFIXES = (("assets",), ("docs", "assets"))

FORBIDDEN_DIR_NAMES = {
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "jobs",
    "checkpoints",
    "node_modules",
    ".mypy_cache",
    ".ruff_cache",
}

FORBIDDEN_FILE_NAMES = {
    ".DS_Store",
    "spend_ledger.db",
    "private_denylist.json",
    "private_denylist_scan.py",
    "config.json",
}

FORBIDDEN_SUFFIXES = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".db-wal",
    ".db-shm",
    ".pyc",
    ".pyo",
    ".log",
    ".key",
    ".pem",
    ".p12",
    ".env",
    ".3mf",
    ".gcode",
}

# Intentional public repo references that should not trip generic patterns
ALLOWED_PUBLIC_URL_SUBSTRINGS = (
    "github.com/demeyer1/autobot-gemini",
    "demeyer1.github.io/autobot-gemini",
    "github.com/trycua/cua",
    "cua.ai/",
    "aistudio.google.com",
    "llmstxt.org",
    "schema.org",
    "shields.io",
    "img.shields.io",
    "w3.org/",
    "apple.com/DTDs",
    "opensource.org/licenses",
    "github.com/SoftFever/OrcaSlicer",
)

# High-confidence secret, credential, path, and PII structural patterns
LINE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "HARDCODED_HOME_PATH",
        re.compile(r"(?i)(?:/Users/|/home/|C:\\Users\\)(?!<user>|example\b|username\b|yourname\b)[A-Za-z0-9._-]+"),
    ),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("GOOGLE_AUTH_KEY", re.compile(r"\bAQ\.[0-9A-Za-z_.-]{30,120}\b")),
    ("GOOGLE_OAUTH_TOKEN", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{36,}|github_pat_[A-Za-z0-9_]{22,})\b")),
    ("OPENAI_OR_SK_KEY", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("PRIVATE_KEY_BLOCK", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("JWT_TOKEN", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    (
        "PERSONAL_OR_WORK_EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|net)\b|users\.noreply\.github\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "SLACK_MEMBER_OR_CHANNEL_ID",
        re.compile(r"\b[UWDCG]0[0-9A-Z]{7,10}\b"),
    ),
    (
        "UUID_V4_LITERAL",
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b"),
    ),
    (
        "REAL_US_PHONE_NUMBER",
        re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?(?!555\b)[2-9]\d{2}\)?[-.\s](?!555\b)[2-9]\d{2}[-.\s]\d{4}(?!\d)"),
    ),
    (
        "PRIVATE_LAN_IP_WITH_PORT_OR_ACCESS",
        re.compile(r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b"),
    ),
)

UNRESOLVED_TEMPLATE_RE = re.compile(r"(?<!\{)\{\{[A-Z0-9_]+\}\}(?!\})")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ENTROPY_TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_-]{28,}")


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def is_allowed_line_context(rule_id: str, line: str, rel_path: str) -> bool:
    # Allow regex definitions inside privacy_gate.py itself
    if rel_path == "security/privacy_gate.py":
        return True
    # Allow explicit placeholder regexes/docs showing blocked example forms
    if rule_id == "HARDCODED_HOME_PATH" and ("/Users/<" in line or "/Users/you" in line or "/Users/alice" in line):
        return True
    # Allow synthetic RFC/FCC 555-01xx or test fixture lines
    if rule_id == "REAL_US_PHONE_NUMBER" and "555" in line:
        return True
    # Allow localhost / test RFC1918 examples only in tests
    if rule_id == "PRIVATE_LAN_IP_WITH_PORT_OR_ACCESS" and rel_path.startswith("mcp_servers/") and "test_" in Path(rel_path).name:
        return True
    # Allow Bambu preset strings like "@BBL H2D" (won't match email TLD, extra guard)
    if rule_id == "PERSONAL_OR_WORK_EMAIL" and "@BBL" in line:
        return True
    return False


def scan_text_blob(rel_path: str, text: str) -> list[str]:
    findings: list[str] = []
    in_templates = rel_path.startswith("templates/") or rel_path in {"deploy/merge_configs.py", "deploy/bootstrap_cua_driver.sh", "deploy/install_or_upgrade.py", "security/privacy_gate.py"}

    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_id, pat in LINE_RULES:
            if pat.search(line) and not is_allowed_line_context(rule_id, line, rel_path):
                findings.append(f"{rel_path}:{lineno}: [{rule_id}] matched forbidden pattern")

        if not in_templates and UNRESOLVED_TEMPLATE_RE.search(line):
            # Ignore documentation examples explaining {{HOME}}
            if rel_path not in {"README.md", "CONTRIBUTING.md", "llms-full.txt"} and not rel_path.startswith("docs/"):
                findings.append(f"{rel_path}:{lineno}: [UNRESOLVED_TEMPLATE_TOKEN] found '{{{{...}}}}' outside templates/")

        # Entropy scan for leaked opaque secrets
        if rel_path not in {"release-manifest.json", "security/privacy_gate.py", "mcp_servers/api-brain-mcp/requirements.lock", "mcp_servers/orcaslicer-mcp/requirements.lock"}:
            if any(u in line for u in ALLOWED_PUBLIC_URL_SUBSTRINGS):
                continue
            for m in ENTROPY_TOKEN_RE.finditer(line):
                tok = m.group(0)
                if HEX64_RE.match(tok):
                    continue
                if tok.startswith("http") or "/" in tok or "-" * 4 in tok or "_" * 4 in tok:
                    continue
                # Skip normal snake_case / PascalCase identifiers with low symbol diversity
                has_digit = any(c.isdigit() for c in tok)
                has_upper = any(c.isupper() for c in tok)
                has_lower = any(c.islower() for c in tok)
                if not (has_digit and has_upper and has_lower):
                    continue
                ent = shannon_entropy(tok)
                if ent >= 4.45 and len(tok) >= 32:
                    findings.append(f"{rel_path}:{lineno}: [HIGH_ENTROPY_TOKEN] len={len(tok)} H={ent:.2f}")

    # Python AST check: zero hardcoded /Users/ or /home/ string constants
    if rel_path.endswith(".py") and rel_path != "security/privacy_gate.py":
        try:
            tree = ast.parse(text, filename=rel_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    val = node.value
                    if re.search(r"(?i)(?:/Users/|/home/)(?!<user>|you\b|alice\b|example\b)[A-Za-z0-9._-]+", val):
                        findings.append(f"{rel_path}:{getattr(node, 'lineno', 0)}: [AST_HARDCODED_PATH] string literal contains home path")
        except SyntaxError as exc:
            findings.append(f"{rel_path}:{exc.lineno or 0}: [PYTHON_SYNTAX_ERROR] {exc.msg}")

    # JSON validity & fragment allowlist check
    if rel_path.endswith(".json"):
        try:
            parsed = json.loads(text)
            if rel_path == "templates/mcp_config.fragment.json":
                keys = set((parsed.get("mcpServers") or {}).keys())
                if not keys.issubset({"cua-driver", "api-brain", "orcaslicer"}):
                    findings.append(f"{rel_path}: [UNEXPECTED_MCP_SERVER_KEY] keys={sorted(keys)}")
        except json.JSONDecodeError as exc:
            findings.append(f"{rel_path}:{exc.lineno}: [INVALID_JSON] {exc.msg}")

    return findings


def iter_repo_files(root: Path) -> Iterable[Path]:
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(root).parts
        if rel_parts and rel_parts[0] == ".git":
            continue
        yield p


def scan_tree(root: Path) -> list[str]:
    findings: list[str] = []
    for p in iter_repo_files(root):
        rel = p.relative_to(root)
        rel_str = rel.as_posix()
        parts = rel.parts

        for part in parts[:-1]:
            if part in FORBIDDEN_DIR_NAMES:
                findings.append(f"{rel_str}: [FORBIDDEN_DIR] '{part}' must not be published")

        if p.name in FORBIDDEN_FILE_NAMES or ".bak-" in p.name or p.name.endswith(".bak"):
            findings.append(f"{rel_str}: [FORBIDDEN_FILE] '{p.name}' must not be published")

        if any(p.name.endswith(suf) for suf in FORBIDDEN_SUFFIXES) or (p.suffix == ".plist" and not p.name.endswith(".plist.tmpl")):
            findings.append(f"{rel_str}: [FORBIDDEN_SUFFIX] '{p.name}' must not be published")

        size = p.stat().st_size
        is_allowed_binary = (
            p.suffix.lower() in ALLOWED_BINARY_SUFFIXES
            and any(
                len(parts) > len(prefix) and parts[: len(prefix)] == prefix
                for prefix in ALLOWED_BINARY_PREFIXES
            )
        )
        if is_allowed_binary:
            if size > MAX_BINARY_ASSET_BYTES:
                findings.append(f"{rel_str}: [ASSET_TOO_LARGE] {size} bytes > {MAX_BINARY_ASSET_BYTES}")
            continue

        if size > MAX_TEXT_FILE_BYTES:
            findings.append(f"{rel_str}: [FILE_TOO_LARGE] {size} bytes > {MAX_TEXT_FILE_BYTES}")
            continue

        raw = p.read_bytes()
        if b"\x00" in raw:
            findings.append(f"{rel_str}: [BINARY_FILE_FORBIDDEN] NUL bytes detected in non-asset file")
            continue

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(f"{rel_str}: [NON_UTF8_FILE] file is not valid UTF-8")
            continue

        findings.extend(scan_text_blob(rel_str, text))

    return findings


def scan_git_history(root: Path) -> list[str]:
    findings: list[str] = []
    if not (root / ".git").exists():
        return findings
    proc = subprocess.run(
        ["git", "-C", str(root), "log", "-p", "--all", "--no-color"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return [f"<git-history>: [GIT_LOG_FAILED] rc={proc.returncode}"]
    cur_file = "<git-commit-meta>"
    for lineno, line in enumerate(proc.stdout.splitlines(), 1):
        if line.startswith("+++ b/"):
            cur_file = line[6:].strip()
            continue
        if cur_file == "security/privacy_gate.py":
            continue
        for rule_id, pat in LINE_RULES:
            if pat.search(line) and not is_allowed_line_context(rule_id, line, cur_file):
                findings.append(f"git-history({cur_file}):{lineno}: [{rule_id}] matched in git history")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Tier-3A Public Fail-Closed Privacy & Security Gate")
    ap.add_argument("--root", default=".", help="Repository root directory to scan")
    ap.add_argument("--git-history", action="store_true", help="Also scan full git log -p --all")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"PRIVACY_GATE: FAIL (root not found: {root})", file=sys.stderr)
        return 2

    findings = scan_tree(root)
    if args.git_history:
        findings.extend(scan_git_history(root))

    file_count = sum(1 for _ in iter_repo_files(root))
    if findings:
        print(f"PRIVACY_GATE: FAIL ({len(findings)} finding(s) across {file_count} files)", file=sys.stderr)
        for item in findings[:100]:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"PRIVACY_GATE: PASS (0 findings across {file_count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
