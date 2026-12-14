#!/usr/bin/env python3
"""Zero-transcript-leak macOS Keychain setup wizard for autobot-gemini (api-brain-mcp).

Captures the user's Gemini Developer API key via a native macOS hidden-input dialog
(osascript `with hidden answer`) or `--stdin` and pipes it via stdin into
`/usr/bin/security -i` so the secret NEVER enters chat logs, disk files, shell
history, or `ps aux` command-line arguments.
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import shlex
import subprocess
import sys

KEYCHAIN_SERVICE = "antigravity-api-brain-gemini"
SECURITY_BIN = "/usr/bin/security"
OSASCRIPT_BIN = "/usr/bin/osascript"
API_KEY_RE = re.compile(r"^(?:AIza[0-9A-Za-z_-]{30,52}|AQ\.[0-9A-Za-z_.-]{30,120})$")


def keychain_has_key() -> bool:
    res = subprocess.run(
        [SECURITY_BIN, "find-generic-password", "-s", KEYCHAIN_SERVICE],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return res.returncode == 0


def prompt_hidden_macos_dialog() -> str:
    applescript = (
        'tell application "System Events"\n'
        '  activate\n'
        '  set dlg to display dialog "Paste your Google AI Studio Gemini API Key (starts with AQ. or AIza...):\\n\\n'
        'Stored directly in macOS Keychain service \'' + KEYCHAIN_SERVICE + '\'.\\n'
        'Never written to chat transcripts, files, or shell history." '
        'default answer "" with title "Autobot-Gemini — Secure Keychain Setup" '
        'buttons {"Cancel", "Save to Keychain"} default button "Save to Keychain" with hidden answer\n'
        '  return text returned of dlg\n'
        'end tell'
    )
    res = subprocess.run(
        [OSASCRIPT_BIN, "-e", applescript],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if res.returncode != 0:
        raise RuntimeError("Keychain dialog cancelled or unavailable.")
    return res.stdout.strip()


def save_key_to_keychain(api_key: str) -> None:
    cleaned = api_key.strip()
    if not API_KEY_RE.match(cleaned):
        raise ValueError(
            "Invalid Gemini API key format (expected key starting with 'AQ.' or 'AIza')."
        )
    account = getpass.getuser()
    # Use `security -i` via stdin so the secret never appears in process argv (`ps aux`)
    cmd_line = (
        f"add-generic-password -a {shlex.quote(account)} "
        f"-s {shlex.quote(KEYCHAIN_SERVICE)} "
        f"-w {shlex.quote(cleaned)} -U\n"
    )
    res = subprocess.run(
        [SECURITY_BIN, "-i"],
        input=cmd_line,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"macOS Keychain write failed (exit {res.returncode}): {err}")


def delete_key_from_keychain() -> bool:
    res = subprocess.run(
        [SECURITY_BIN, "delete-generic-password", "-s", KEYCHAIN_SERVICE],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return res.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Secure macOS Keychain helper for autobot-gemini.")
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("--status", action="store_true", help="Check if Keychain entry exists (never prints key)")
    grp.add_argument("--gui-prompt", action="store_true", help="Open native macOS hidden-input dialog and save key")
    grp.add_argument("--stdin", action="store_true", help="Read API key from stdin and save to Keychain")
    grp.add_argument("--delete", action="store_true", help="Remove stored API key from Keychain")
    args = ap.parse_args()

    try:
        if args.status:
            print(json.dumps({
                "ok": True,
                "service": KEYCHAIN_SERVICE,
                "keychain_key_configured": keychain_has_key(),
            }))
            return 0
        if args.delete:
            removed = delete_key_from_keychain()
            print(json.dumps({
                "ok": True,
                "service": KEYCHAIN_SERVICE,
                "removed": removed,
                "keychain_key_configured": keychain_has_key(),
            }))
            return 0
        if args.gui_prompt:
            secret = prompt_hidden_macos_dialog()
        else:
            secret = sys.stdin.read().strip()

        save_key_to_keychain(secret)
        del secret
        print(json.dumps({
            "ok": True,
            "service": KEYCHAIN_SERVICE,
            "keychain_key_configured": keychain_has_key(),
            "exposure": "zero_chat_zero_argv_zero_file",
        }))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "service": KEYCHAIN_SERVICE, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
