"""Local execution tools for the Raw Gemini API Brain, with Ultra-only CUA delegation."""

from __future__ import annotations

import getpass
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

MAX_TOOL_OUTPUT_CHARS = 64_000
MAX_SEARCH_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB per file cap for search_files
DEFAULT_SEARCH_TIMEOUT_SEC = 15.0
SEARCH_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".next",
        ".cache",
        "renders",
    }
)
BINARY_FILE_EXTS = frozenset(
    {
        ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mpeg", ".mpg",
        ".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".tiff", ".tif", ".bmp", ".ico", ".psd", ".ai",
        ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".pkg",
        ".3mf", ".stl", ".obj", ".step", ".stp", ".blend", ".fbx", ".glb", ".gltf",
        ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm",
        ".bin", ".so", ".dylib", ".a", ".o", ".pyc", ".pyo", ".whl", ".exe", ".dll", ".class", ".jar",
        ".ttf", ".otf", ".woff", ".woff2",
        ".parquet", ".arrow", ".npy", ".npz", ".pt", ".pth", ".onnx", ".safetensors", ".gguf",
    }
)
CUA_DRIVER_BIN = (
    os.environ.get("CUA_DRIVER_BIN")
    or shutil.which("cua-driver")
    or str(Path.home() / ".local" / "bin" / "cua-driver")
)
AGY_BIN = shutil.which("agy") or "/opt/homebrew/bin/agy"
DEFAULT_LANGUAGE_SERVER_BIN = "/Applications/Antigravity.app/Contents/Resources/bin/language_server"
DEFAULT_PLUGIN_BIN_ROOT = Path.home() / ".gemini" / "antigravity" / "plugin_bin"
DEFAULT_MCP_CONFIG_PATH = Path.home() / ".gemini" / "config" / "mcp_config.json"
STRIPPED_API_ENV_KEYS = (
    "GEMINI_API_KEY",
    "API_BRAIN_GEMINI_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
    "ANTIGRAVITY_PLUGIN_SHIM_DIR",
    "ANTIGRAVITY_SOURCE_METADATA",
)
_PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_STDLIB_WHICH = shutil.which

# Hard safety denylist for run_command (never alter OS security/Keychain/disks)
BLOCKED_CMD_PATTERNS = [
    r"\brm\s+(?:-[a-zA-Z]+\s+)*-[a-zA-Z]*r[a-zA-Z]*\s+(?:-[a-zA-Z]+\s+)*/(?:\s|$|\*)",
    r"--no-preserve-root",
    r"\bdiskutil\s+erase",
    r"\bcsrutil\b",
    r"\bsecurity\s+find-(?:generic|internet)-password\b",
    r"\bsecurity\s+(?:dump-keychain|export)\b",
    r"/Library/Application Support/com\.apple\.TCC",
]


class ToolCancelledError(Exception):
    """Raised when an active local tool execution is cancelled via cancel_event."""


def _ensure_plugin_cli_shims() -> str | None:
    """Materialize non-recursive Antigravity plugin-cli shims (gslides, gdrive, gmail, gcalendar, gdocs, gsheets)."""
    ls_bin = (
        os.environ.get("API_BRAIN_LANGUAGE_SERVER_BIN")
        or os.environ.get("ANTIGRAVITY_AGENTAPI_EXE")
        or DEFAULT_LANGUAGE_SERVER_BIN
    )
    pbin_root = Path(os.environ.get("API_BRAIN_PLUGIN_BIN_ROOT") or DEFAULT_PLUGIN_BIN_ROOT).expanduser()
    if not Path(ls_bin).is_file() or not pbin_root.is_dir():
        return None
    uid_tag = str(os.getuid()) if hasattr(os, "getuid") else getpass.getuser()
    shim_dir = Path(
        os.environ.get("API_BRAIN_PLUGIN_SHIMS_DIR")
        or (Path(tempfile.gettempdir()) / f"api-brain-plugin-shims-{uid_tag}")
    ).expanduser()
    try:
        shim_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(shim_dir, 0o700)
        except OSError:
            pass
    except OSError:
        return None

    active_names: set[str] = set()
    for entry in sorted(pbin_root.iterdir()):
        name = entry.name
        if not entry.is_dir() or not _PLUGIN_NAME_RE.match(name):
            continue
        real_bin = entry / name
        if not (real_bin.is_file() and os.access(real_bin, os.X_OK)):
            continue
        active_names.add(name)
        shim_path = shim_dir / name
        # Set explicit PATH pointing directly to the real plugin binary dir so language_server never self-recurses
        shim_body = (
            "#!/bin/sh\n"
            f'PATH="{entry}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" '
            f"exec '{ls_bin}' plugin-cli {name} \"$@\"\n"
        )
        needs_write = True
        if shim_path.is_file():
            try:
                if shim_path.read_text(encoding="utf-8") == shim_body and os.access(shim_path, os.X_OK):
                    needs_write = False
            except OSError:
                needs_write = True
        if needs_write:
            tmp_shim = shim_dir / f".{name}.{os.getpid()}.tmp"
            try:
                tmp_shim.write_text(shim_body, encoding="utf-8")
                os.chmod(tmp_shim, 0o755)
                os.replace(tmp_shim, shim_path)
            except OSError:
                try:
                    tmp_shim.unlink(missing_ok=True)
                except OSError:
                    pass

    # Prune stale shims whose plugin directory was uninstalled
    try:
        for existing in shim_dir.iterdir():
            if existing.is_file() and not existing.name.startswith(".") and existing.name not in active_names:
                existing.unlink(missing_ok=True)
    except OSError:
        pass

    return str(shim_dir) if active_names else None


def _sanitized_sub_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_API_ENV_KEYS}
    raw_path = env.get("PATH", "")
    # Drop any ephemeral per-turn Antigravity temp shim dirs that may have been deleted
    cleaned_parts = [
        p for p in raw_path.split(":")
        if p and "/agy-plugin-cli-" not in p
    ]
    shim_dir = _ensure_plugin_cli_shims()
    if shim_dir:
        cleaned_parts = [shim_dir, *[p for p in cleaned_parts if p != shim_dir]]
        env["API_BRAIN_ACTIVE_SHIMS_DIR"] = shim_dir
    if cleaned_parts:
        env["PATH"] = ":".join(cleaned_parts)
    return env


def _opt_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    return str(val)


def _opt_int(val: Any, default: int) -> int:
    if val is None or val == "":
        return default
    return int(val)


def _opt_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no", ""):
        return False
    return bool(val)


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head - 80
    return f"{text[:head]}\n\n... [truncated {len(text) - limit:,} chars] ...\n\n{text[-tail:]}"


def _resolve_path(path: str, workspace: str = "") -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute() and workspace:
        p = Path(workspace).expanduser() / p
    return p.resolve()


def _is_binary_file(path: Path) -> bool:
    if path.suffix.lower() in BINARY_FILE_EXTS:
        return True
    try:
        with path.open("rb") as f:
            head = f.read(4096)
        return b"\x00" in head
    except Exception:
        return True


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate an entire process group cleanly so grandchild processes never leak or hold pipes open."""
    pgid = proc.pid
    sigterm = getattr(signal, "SIGTERM", 15)
    sigkill = getattr(signal, "SIGKILL", sigterm)
    killpg_available = hasattr(os, "killpg")
    if killpg_available:
        try:
            os.killpg(pgid, sigterm)
        except ProcessLookupError:
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
            return
        except (PermissionError, OSError):
            killpg_available = False
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
    else:
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    deadline = time.monotonic() + 0.5
    if killpg_available:
        while True:
            proc.poll()
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
                return
            except (PermissionError, OSError):
                killpg_available = False
                break
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            time.sleep(min(0.05, rem))

    if not killpg_available:
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            return
        except subprocess.TimeoutExpired:
            pass

    if killpg_available:
        try:
            os.killpg(pgid, sigkill)
        except ProcessLookupError:
            pass
        except (PermissionError, OSError):
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
    else:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    try:
        proc.wait(timeout=1.0)
    except Exception:
        pass


def _run_subprocess_bounded(
    cmd: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_sec: float = 120.0,
    cancel_event: Any | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run subprocess in its own process group with hard timeout & cooperative cancel_event teardown."""
    if cancel_event is not None and cancel_event.is_set():
        raise ToolCancelledError("Tool execution cancelled before launch.")

    timeout_val = max(0.5, float(timeout_sec))
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        **popen_kwargs,
    )
    deadline = time.monotonic() + timeout_val

    try:
        if cancel_event is None:
            out, err = proc.communicate(timeout=timeout_val)
            return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

        while True:
            if cancel_event.is_set():
                _kill_process_group(proc)
                try:
                    proc.communicate(timeout=0.5)
                except Exception:
                    pass
                raise ToolCancelledError("Tool execution cancelled.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _kill_process_group(proc)
                try:
                    proc.communicate(timeout=0.5)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(cmd, timeout_val)
            try:
                out, err = proc.communicate(timeout=min(0.25, remaining))
                return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
            except subprocess.TimeoutExpired:
                continue
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=0.5)
        except Exception:
            pass
        raise
    except ToolCancelledError:
        raise
    except Exception:
        _kill_process_group(proc)
        raise


def _find_rg() -> str | None:
    found = shutil.which("rg")
    if found:
        return found
    # Only probe default Homebrew/local locations when shutil.which hasn't been monkeypatched in tests
    if shutil.which is _STDLIB_WHICH:
        for cand in ("/opt/homebrew/bin/rg", "/usr/local/bin/rg"):
            if Path(cand).exists():
                return cand
    return None


def _strip_trailing_usage_footer(text: str) -> str:
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) >= 2:
        cleaned = lines[-1].strip().strip(" \t`*_-~>\"'")
        if cleaned.startswith("[Usage |") and cleaned.endswith("]"):
            lines.pop()
    return "\n".join(lines).strip()


def tool_read_file(path: str, start_line: int = 1, end_line: int | None = None, workspace: str = "") -> dict[str, Any]:
    try:
        if not path or not path.strip():
            return {"error": "path is required."}
        p = _resolve_path(path, workspace)
        if not p.exists():
            return {"error": f"File not found: {p}"}
        if p.is_dir():
            return {"error": f"Path is a directory, use list_dir: {p}"}
        if _is_binary_file(p):
            return {"error": f"Binary file cannot be read as text: {p} ({p.stat().st_size:,} bytes)"}
        s = max(1, int(start_line or 1))
        raw_end = int(end_line) if end_line is not None and int(end_line) > 0 else (s + 399)
        target_end = max(s, raw_end)

        # Stream lines to avoid loading multi-hundred-MB logs/transcripts completely into RAM
        numbered: list[str] = []
        total_lines = 0
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for idx, raw_line in enumerate(f, 1):
                total_lines = idx
                if s <= idx <= target_end:
                    numbered.append(f"{idx}: {raw_line.rstrip(chr(10)).rstrip(chr(13))}")
        if total_lines == 0:
            return {"path": str(p), "total_lines": 0, "showing": "0-0", "content": ""}
        if s > total_lines:
            return {
                "path": str(p),
                "total_lines": total_lines,
                "showing": f"{s}-{total_lines}",
                "content": "",
            }
        actual_end = min(total_lines, target_end)
        return {
            "path": str(p),
            "total_lines": total_lines,
            "showing": f"{s}-{actual_end}",
            "content": _truncate("\n".join(numbered)),
        }
    except Exception as exc:
        return {"error": str(exc)}


def tool_write_file(path: str, content: str, workspace: str = "", append: bool = False) -> dict[str, Any]:
    try:
        if not path or not path.strip():
            return {"error": "path is required."}
        p = _resolve_path(path, workspace)
        p.parent.mkdir(parents=True, exist_ok=True)
        do_append = _opt_bool(append, False)
        mode = "a" if do_append else "w"
        with p.open(mode, encoding="utf-8") as f:
            f.write(content)
        written_bytes = len(content.encode("utf-8"))
        total_bytes = p.stat().st_size
        return {
            "ok": True,
            "path": str(p),
            "bytes": written_bytes,
            "append": do_append,
            "total_bytes": total_bytes,
        }
    except Exception as exc:
        return {"error": str(exc)}


def tool_edit_file(path: str, target: str, replacement: str, workspace: str = "") -> dict[str, Any]:
    try:
        if not path or not path.strip():
            return {"error": "path is required."}
        if not target:
            return {"error": "Target string must be non-empty."}
        p = _resolve_path(path, workspace)
        if not p.exists():
            return {"error": f"File not found: {p}"}
        text = p.read_text(encoding="utf-8")
        count = text.count(target)
        if count == 0:
            return {"error": "Target string not found in file; no changes made."}
        updated = text.replace(target, replacement)
        p.write_text(updated, encoding="utf-8")
        return {"ok": True, "path": str(p), "replacements": count}
    except Exception as exc:
        return {"error": str(exc)}


def tool_list_dir(path: str = ".", max_entries: int = 120, workspace: str = "") -> dict[str, Any]:
    try:
        p = _resolve_path(path, workspace)
        if not p.exists():
            return {"error": f"Directory not found: {p}"}
        if not p.is_dir():
            return {"error": f"Path is not a directory: {p}"}

        def _safe_sort_key(item: Path) -> tuple[bool, str]:
            try:
                return (not item.is_dir(), item.name.lower())
            except OSError:
                return (True, item.name.lower())

        entries = []
        for item in sorted(p.iterdir(), key=_safe_sort_key)[: max(1, int(max_entries))]:
            try:
                if item.is_dir():
                    kind = "dir"
                    size = 0
                elif item.is_file():
                    kind = "file"
                    size = item.stat().st_size
                elif item.is_symlink():
                    kind = "symlink"
                    size = 0
                else:
                    kind = "other"
                    size = 0
            except OSError:
                kind = "symlink" if item.is_symlink() else "unknown"
                size = 0
            entries.append({"name": item.name, "kind": kind, "bytes": size})
        return {"path": str(p), "count": len(entries), "entries": entries}
    except Exception as exc:
        return {"error": str(exc)}


def tool_search_files(
    pattern: str,
    directory: str = ".",
    max_matches: int = 80,
    workspace: str = "",
    timeout_sec: float = DEFAULT_SEARCH_TIMEOUT_SEC,
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    try:
        if not pattern:
            return {"error": "pattern is required."}
        root = _resolve_path(directory or ".", workspace)
        if not root.exists():
            return {"error": f"Directory not found: {root}"}
        limit_matches = max(1, int(max_matches or 80))
        budget_sec = max(0.5, float(timeout_sec or DEFAULT_SEARCH_TIMEOUT_SEC))
        is_single_file = root.is_file()
        per_file_cap = limit_matches if is_single_file else min(limit_matches, 25)

        if is_single_file and _is_binary_file(root):
            return {"root": str(root), "matches": 0, "files_scanned": 0, "files_skipped": 1, "output": ""}

        rg = _find_rg()
        if rg:
            glob_args: list[str] = []
            if not is_single_file:
                for d in sorted(SEARCH_SKIP_DIRS):
                    glob_args.extend(["-g", f"!{d}", "-g", f"!**/{d}/**"])
                for ext in sorted(BINARY_FILE_EXTS):
                    glob_args.extend(["-g", f"!*{ext}"])
            cmd = [
                rg,
                "--hidden",
                "--no-ignore",
                "-n",
                "--no-heading",
                "--color",
                "never",
                "--max-count",
                str(per_file_cap),
                "--max-filesize",
                f"{MAX_SEARCH_FILE_BYTES // (1024 * 1024)}M",
                *glob_args,
                "-e",
                pattern,
                str(root),
            ]
            res = _run_subprocess_bounded(cmd, timeout_sec=budget_sec, cancel_event=cancel_event)
            if res.returncode in (0, 1):
                lines = res.stdout.splitlines()[:limit_matches]
                return {"root": str(root), "matches": len(lines), "output": _truncate("\n".join(lines))}
            err_msg = (res.stderr or f"rg exited with code {res.returncode}").strip()
            err_low = err_msg.lower()
            is_regex_fallback = res.returncode == 2 and any(
                tok in err_low
                for tok in (
                    "look-around",
                    "backreferences",
                    "is not supported",
                )
            )
            if not is_regex_fallback:
                return {"error": err_msg}

        # Bounded streaming pure-Python fallback (skips binary/media files, caps per-file size & wall time)
        rx = re.compile(pattern)
        deadline = time.monotonic() + budget_sec
        found: list[str] = []
        files_scanned = 0
        files_skipped = 0
        timed_out = False

        if is_single_file:
            walk_items = [(str(root.parent), [], [root.name])]
        else:
            walk_items = os.walk(root)

        for dirpath, dirnames, filenames in walk_items:
            if cancel_event is not None and cancel_event.is_set():
                raise ToolCancelledError("Tool execution cancelled.")
            if time.monotonic() >= deadline:
                timed_out = True
                break
            dirnames[:] = [d for d in dirnames if d not in SEARCH_SKIP_DIRS]
            for fn in filenames:
                if cancel_event is not None and cancel_event.is_set():
                    raise ToolCancelledError("Tool execution cancelled.")
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                fp = Path(dirpath) / fn
                if fp.suffix.lower() in BINARY_FILE_EXTS:
                    files_skipped += 1
                    continue
                try:
                    st = fp.stat()
                    if not os.path.isfile(fp) or st.st_size == 0 or st.st_size > MAX_SEARCH_FILE_BYTES:
                        files_skipped += 1
                        continue
                    with fp.open("rb") as bf:
                        head = bf.read(4096)
                    if b"\x00" in head:
                        files_skipped += 1
                        continue
                    files_scanned += 1
                    per_file_hits = 0
                    with fp.open("r", encoding="utf-8", errors="ignore") as tf:
                        for idx, ln in enumerate(tf, 1):
                            if (idx & 255) == 0:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise ToolCancelledError("Tool execution cancelled.")
                                if time.monotonic() >= deadline:
                                    timed_out = True
                                    break
                            if rx.search(ln):
                                found.append(f"{fp}:{idx}:{ln.rstrip()[:200]}")
                                per_file_hits += 1
                                if len(found) >= limit_matches or per_file_hits >= per_file_cap:
                                    break
                    if timed_out or len(found) >= limit_matches:
                        break
                except ToolCancelledError:
                    raise
                except Exception:
                    continue
            if timed_out or len(found) >= limit_matches:
                break

        out: dict[str, Any] = {
            "root": str(root),
            "matches": len(found),
            "files_scanned": files_scanned,
            "files_skipped": files_skipped,
            "output": _truncate("\n".join(found)),
        }
        if timed_out:
            out["timed_out"] = True
            out["note"] = (
                f"Search stopped at {budget_sec:.1f}s safety limit (skipped binary/files >2MB). "
                "Narrow `directory` to a specific subfolder for complete results."
            )
        return out
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except subprocess.TimeoutExpired:
        return {"error": f"search_files timed out after {timeout_sec}s; narrow directory or pattern."}
    except Exception as exc:
        return {"error": str(exc)}


def _resolve_shell_command(command: str, *, zsh_path: Path = Path("/bin/zsh")) -> list[str]:
    """Resolve the best available local shell across macOS, Linux/Docker, and Windows."""
    if os.name == "nt":
        comspec = os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe"
        return [comspec, "/d", "/s", "/c", command]
    if zsh_path.exists():
        return [str(zsh_path), "-lc", command]
    zsh_bin = shutil.which("zsh")
    if zsh_bin:
        return [zsh_bin, "-lc", command]
    bash_bin = shutil.which("bash")
    if bash_bin:
        return [bash_bin, "-lc", command]
    sh_bin = shutil.which("sh") or "/bin/sh"
    return [sh_bin, "-c", command]


def tool_run_command(
    command: str,
    cwd: str = "",
    timeout_sec: float = 120,
    workspace: str = "",
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    for pat in BLOCKED_CMD_PATTERNS:
        if re.search(pat, command, re.IGNORECASE):
            return {"error": "Command blocked by local OS/Keychain safety policy."}
    work_dir = str(_resolve_path(cwd, workspace)) if cwd else (workspace or os.getcwd())
    eff_timeout = min(300.0, max(1.0, float(timeout_sec or 120)))
    sub_env = _sanitized_sub_env()
    # Preserve full POSIX login shell init while keeping authenticated Workspace plugin shims first on PATH
    if os.name != "nt" and sub_env.get("API_BRAIN_ACTIVE_SHIMS_DIR"):
        wrapped_cmd = (
            'if [ -n "${API_BRAIN_ACTIVE_SHIMS_DIR:-}" ]; then export PATH="$API_BRAIN_ACTIVE_SHIMS_DIR:$PATH"; fi\n'
            + command
        )
    else:
        wrapped_cmd = command
    try:
        res = _run_subprocess_bounded(
            _resolve_shell_command(wrapped_cmd),
            cwd=work_dir,
            env=sub_env,
            timeout_sec=eff_timeout,
            cancel_event=cancel_event,
        )
        return {
            "exit_code": res.returncode,
            "stdout": _truncate(res.stdout, MAX_TOOL_OUTPUT_CHARS // 2),
            "stderr": _truncate(res.stderr, MAX_TOOL_OUTPUT_CHARS // 4),
        }
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except subprocess.TimeoutExpired:
        return {"error": f"Command timed out after {eff_timeout:.1f}s."}
    except Exception as exc:
        return {"error": str(exc)}


def tool_cua_via_ultra(
    instruction: str,
    timeout_sec: float = 240,
    workspace: str = "",
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    """Delegate Chrome/macOS GUI CUA steps to Ultra subscription (`agy -p`) at $0 API cost."""
    if not instruction or not instruction.strip():
        return {"error": "instruction is required."}
    if not Path(AGY_BIN).exists():
        return {"error": f"Antigravity CLI not found at {AGY_BIN}."}
    wrapped_prompt = (
        "[API_BRAIN_CUA_SUBAGENT]\n"
        "You are executing ONLY a focused Computer-Use (CUA) UI subtask on behalf of the "
        "API Brain. NEVER call any `api-brain` MCP tools (`api_brain_run`, `api_brain_start`, `api_brain_ping`, "
        "`api_brain_turn_stats`, etc.) — you are already the delegated Ultra CUA worker. "
        "NEVER run async/background shell commands (never background with `&` and never use asynchronous polling); "
        f"run all `{CUA_DRIVER_BIN} call` commands synchronously in the foreground. "
        "Do NOT call `api_brain_turn_stats` and do NOT output any `[Usage | ...]` footer. "
        f"Follow the macbook-ultra-cua playbook (prefer batched `{CUA_DRIVER_BIN} call` Chrome CDP "
        "calls with semantic_v2 and include_screenshot:false when possible, or macOS AX tokens). "
        "Execute the exact UI steps below, verify the post-action state, clean up any temporary session, "
        "and return a concise, factual summary of what you observed and did:\n\n"
        f"{instruction}"
    )
    # Strip any API key env vars so `agy -p` strictly uses the user's flat-rate Ultra OAuth subscription,
    # and mark API_BRAIN_SUBAGENT=1 so the global Stop hook skips this subagent cleanly.
    sub_env = _sanitized_sub_env()
    sub_env["API_BRAIN_SUBAGENT"] = "1"
    cua_cwd = workspace if (workspace and Path(workspace).expanduser().is_dir()) else str(Path.home())
    eff_timeout = min(600.0, max(1.0, float(timeout_sec or 240)))
    try:
        res = _run_subprocess_bounded(
            [AGY_BIN, "-p", wrapped_prompt, "--model", "gemini-4-neon-xhigh", "--output-format", "text", "--dangerously-skip-permissions"],
            cwd=cua_cwd,
            env=sub_env,
            timeout_sec=eff_timeout,
            cancel_event=cancel_event,
        )
        raw_out = res.stdout.strip() or res.stderr.strip()
        cleaned_out = _strip_trailing_usage_footer(raw_out) or raw_out
        return {
            "executed_via": "ultra_subscription_cua ($0 API)",
            "exit_code": res.returncode,
            "result": _truncate(cleaned_out, MAX_TOOL_OUTPUT_CHARS),
        }
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except subprocess.TimeoutExpired:
        return {"error": f"Ultra CUA delegation timed out after {eff_timeout:.1f}s."}
    except Exception as exc:
        return {"error": str(exc)}


def tool_cua_driver_call(
    tool: str,
    args_json: str | dict[str, Any] | None = "{}",
    timeout_sec: float = 60,
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    """Fast zero-LLM-token direct call to local cua-driver socket for deterministic DOM/window reads."""
    if not tool or not tool.strip():
        return {"error": "tool name is required."}
    if not Path(CUA_DRIVER_BIN).exists():
        return {"error": f"cua-driver binary not found at {CUA_DRIVER_BIN}"}
    try:
        if isinstance(args_json, dict):
            parsed = args_json
        else:
            raw = (args_json or "").strip()
            parsed = json.loads(raw) if raw else {}
        if parsed is None:
            parsed = {}
        if not isinstance(parsed, dict):
            return {"error": "args_json must decode to a JSON object."}
    except Exception as exc:
        return {"error": f"Invalid args_json: {exc}"}
    eff_timeout = min(60.0, max(1.0, float(timeout_sec or 60)))
    try:
        res = _run_subprocess_bounded(
            [CUA_DRIVER_BIN, "call", tool.strip(), json.dumps(parsed)],
            timeout_sec=eff_timeout,
            cancel_event=cancel_event,
        )
        return {
            "exit_code": res.returncode,
            "output": _truncate(res.stdout.strip() or res.stderr.strip(), MAX_TOOL_OUTPUT_CHARS),
        }
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except subprocess.TimeoutExpired:
        return {"error": f"cua_driver_call timed out after {eff_timeout:.1f}s."}
    except Exception as exc:
        return {"error": str(exc)}


def tool_mcp_server_call(
    server: str,
    action: str = "call_tool",
    tool: str = "",
    args_json: str | dict[str, Any] | None = "{}",
    timeout_sec: float = 120,
    workspace: str = "",
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    """Invoke a local stdio MCP server from ~/.gemini/config/mcp_config.json (e.g., orcaslicer) directly at 0 Ultra tokens."""
    srv = (server or "").strip()
    if not srv:
        return {"error": "server name is required."}
    if srv == "api-brain":
        return {"error": "Recursive calls to 'api-brain' are forbidden."}
    act = (action or "call_tool").strip().lower()
    if act not in ("list_tools", "call_tool"):
        return {"error": f"Unsupported action '{action}'. Choose 'list_tools' or 'call_tool'."}
    if act == "call_tool" and not (tool or "").strip():
        return {"error": "tool name is required when action='call_tool'."}

    cfg_path = Path(os.environ.get("API_BRAIN_MCP_CONFIG_PATH") or DEFAULT_MCP_CONFIG_PATH).expanduser()
    if not cfg_path.is_file():
        return {"error": f"MCP config not found at {cfg_path}"}
    try:
        mcp_servers = json.loads(cfg_path.read_text(encoding="utf-8")).get("mcpServers") or {}
    except Exception as exc:
        return {"error": f"Failed to parse {cfg_path}: {exc}"}

    available = sorted(k for k in mcp_servers.keys() if k != "api-brain")
    sc = mcp_servers.get(srv)
    if not isinstance(sc, dict) or not sc.get("command"):
        return {"error": f"Unknown MCP server '{srv}'. Available local MCP servers: {available}"}

    try:
        if isinstance(args_json, dict):
            parsed_args = args_json
        else:
            raw = (args_json or "").strip()
            parsed_args = json.loads(raw) if raw else {}
        if parsed_args is None:
            parsed_args = {}
        if not isinstance(parsed_args, dict):
            return {"error": "args_json must decode to a JSON object."}
    except Exception as exc:
        return {"error": f"Invalid args_json: {exc}"}

    cmd_list = [str(sc["command"]), *[str(a) for a in (sc.get("args") or [])]]
    sub_env = _sanitized_sub_env()
    for k, v in (sc.get("env") or {}).items():
        sub_env[str(k)] = str(v)
    work_dir = workspace if (workspace and Path(workspace).expanduser().is_dir()) else os.getcwd()
    eff_timeout = min(300.0, max(1.0, float(timeout_sec or 120)))
    deadline = time.monotonic() + eff_timeout

    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            cmd_list,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=work_dir,
            env=sub_env,
            **popen_kwargs,
        )
        line_q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            assert proc is not None and proc.stdout is not None
            try:
                for ln in proc.stdout:
                    line_q.put(ln)
            except Exception:
                pass
            finally:
                line_q.put(None)

        threading.Thread(target=_reader, daemon=True).start()

        def _send(msg: dict[str, Any]) -> None:
            assert proc is not None and proc.stdin is not None
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def _recv_id(target_id: int) -> dict[str, Any]:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise ToolCancelledError("Tool execution cancelled.")
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise subprocess.TimeoutExpired(cmd_list, eff_timeout)
                try:
                    item = line_q.get(timeout=min(0.25, rem))
                except queue.Empty:
                    if proc is not None and proc.poll() is not None and line_q.empty():
                        err_txt = ""
                        try:
                            if proc.stderr is not None:
                                err_txt = proc.stderr.read()[:600]
                        except Exception:
                            pass
                        raise RuntimeError(f"MCP server '{srv}' exited prematurely (rc={proc.returncode}). {err_txt}".strip())
                    continue
                if item is None:
                    err_txt = ""
                    try:
                        if proc is not None and proc.stderr is not None:
                            err_txt = proc.stderr.read()[:600]
                    except Exception:
                        pass
                    rc_val = proc.poll() if proc is not None else None
                    raise RuntimeError(f"EOF from MCP server '{srv}' (rc={rc_val}). {err_txt}".strip())
                s = item.strip()
                if not s or not s.startswith("{"):
                    continue
                try:
                    obj = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if obj.get("id") == target_id:
                    return obj

        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "api-brain-mcp", "version": "2.4.0"},
                },
            }
        )
        init_resp = _recv_id(1)
        if "error" in init_resp:
            return {"error": f"MCP initialize error from '{srv}': {init_resp['error']}"}
        _send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        if act == "list_tools":
            _send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            resp = _recv_id(2)
            if "error" in resp:
                return {"error": f"MCP tools/list error from '{srv}': {resp['error']}"}
            tools_list = (resp.get("result") or {}).get("tools") or []
            compact = [
                {
                    "name": t.get("name"),
                    "description": str(t.get("description") or "")[:400],
                    "inputSchema": t.get("inputSchema"),
                }
                for t in tools_list
            ]
            return {"server": srv, "tool_count": len(compact), "tools": compact}

        _send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool.strip(), "arguments": parsed_args},
            }
        )
        resp = _recv_id(2)
        if "error" in resp:
            return {"error": f"MCP tools/call error from '{srv}.{tool.strip()}': {resp['error']}"}
        res_obj = resp.get("result") or {}
        raw_json = json.dumps(res_obj, ensure_ascii=False)
        return {
            "server": srv,
            "tool": tool.strip(),
            "is_error": bool(res_obj.get("isError", False)),
            "result": _truncate(raw_json, MAX_TOOL_OUTPUT_CHARS),
        }
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except subprocess.TimeoutExpired:
        return {"error": f"mcp_server_call('{srv}') timed out after {eff_timeout:.1f}s."}
    except Exception as exc:
        return {"error": str(exc)}
    finally:
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            _kill_process_group(proc)


def execute_tool(
    name: str,
    args: dict[str, Any] | None,
    workspace: str = "",
    *,
    max_timeout_sec: float | None = None,
    cancel_event: Any | None = None,
) -> dict[str, Any]:
    safe_args = args if isinstance(args, dict) else {}

    def _clamp(base: float, min_val: float = 1.0) -> float:
        if max_timeout_sec is None:
            return max(min_val, float(base))
        return max(min_val, min(float(base), max(min_val, float(max_timeout_sec))))

    try:
        if cancel_event is not None and cancel_event.is_set():
            return {"error": "Tool execution cancelled.", "cancelled": True}
        if name == "read_file":
            raw_end = safe_args.get("end_line")
            return tool_read_file(
                path=_opt_str(safe_args.get("path"), ""),
                start_line=_opt_int(safe_args.get("start_line"), 1),
                end_line=_opt_int(raw_end, 0) or None if raw_end is not None else None,
                workspace=workspace,
            )
        if name == "write_file":
            return tool_write_file(
                path=_opt_str(safe_args.get("path"), ""),
                content=_opt_str(safe_args.get("content"), ""),
                workspace=workspace,
                append=_opt_bool(safe_args.get("append"), False),
            )
        if name == "edit_file":
            return tool_edit_file(
                path=_opt_str(safe_args.get("path"), ""),
                target=_opt_str(safe_args.get("target"), ""),
                replacement=_opt_str(safe_args.get("replacement"), ""),
                workspace=workspace,
            )
        if name == "list_dir":
            return tool_list_dir(
                path=_opt_str(safe_args.get("path"), ".") or ".",
                max_entries=_opt_int(safe_args.get("max_entries"), 120),
                workspace=workspace,
            )
        if name == "search_files":
            return tool_search_files(
                pattern=_opt_str(safe_args.get("pattern"), ""),
                directory=_opt_str(safe_args.get("directory"), ".") or ".",
                max_matches=_opt_int(safe_args.get("max_matches"), 80),
                workspace=workspace,
                timeout_sec=_clamp(DEFAULT_SEARCH_TIMEOUT_SEC, min_val=0.5),
                cancel_event=cancel_event,
            )
        if name == "run_command":
            base_to = float(_opt_int(safe_args.get("timeout_sec"), 120))
            return tool_run_command(
                command=_opt_str(safe_args.get("command"), ""),
                cwd=_opt_str(safe_args.get("cwd"), ""),
                timeout_sec=_clamp(base_to),
                workspace=workspace,
                cancel_event=cancel_event,
            )
        if name == "delegate_cua_to_ultra":
            base_to = float(_opt_int(safe_args.get("timeout_sec"), 240))
            return tool_cua_via_ultra(
                instruction=_opt_str(safe_args.get("instruction"), ""),
                timeout_sec=_clamp(base_to),
                workspace=workspace,
                cancel_event=cancel_event,
            )
        if name == "cua_driver_call":
            raw_aj = safe_args.get("args_json")
            return tool_cua_driver_call(
                tool=_opt_str(safe_args.get("tool"), ""),
                args_json=raw_aj if isinstance(raw_aj, dict) else _opt_str(raw_aj, "{}"),
                timeout_sec=_clamp(60.0),
                cancel_event=cancel_event,
            )
        if name == "mcp_server_call":
            raw_aj = safe_args.get("args_json")
            base_to = float(_opt_int(safe_args.get("timeout_sec"), 120))
            return tool_mcp_server_call(
                server=_opt_str(safe_args.get("server"), ""),
                action=_opt_str(safe_args.get("action"), "call_tool") or "call_tool",
                tool=_opt_str(safe_args.get("tool"), ""),
                args_json=raw_aj if isinstance(raw_aj, dict) else _opt_str(raw_aj, "{}"),
                timeout_sec=_clamp(base_to),
                workspace=workspace,
                cancel_event=cancel_event,
            )
        return {"error": f"Unknown tool: {name}"}
    except ToolCancelledError:
        return {"error": "Tool execution cancelled.", "cancelled": True}
    except Exception as exc:
        return {"error": f"Invalid arguments for tool '{name}': {exc}"}
