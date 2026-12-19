#!/usr/bin/env python3
"""Idempotent two-phase atomic installer, upgrader, and rollback engine for autobot-gemini.

Phases:
  1. --preflight               Verify idle sessions (5-source check) + release-manifest SHA-256.
  2. --prepare-and-cutover-code
                               Snapshot rollback backup, bootstrap cua-driver / venvs / rg,
                               run offline staging pytest, engage maintenance.lock, and
                               atomically swap MCP servers + bin scripts + mcp_config.json + hooks.json.
                               (Deliberately holds back GEMINI.md and skills until MCP restart!)
  3. --cutover-docs            Fail-closed restart verification (new PID + lstart >= mtime on upgrade),
                               atomically activate GEMINI.md managed block + public skills,
                               and lift maintenance.lock.
  4. --rollback [--unlock]     Atomically restore pre-upgrade snapshot; keeps maintenance.lock until --unlock.
"""

from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from merge_configs import (  # noqa: E402
    atomic_write_text,
    merge_gemini_md,
    merge_hooks_config,
    merge_mcp_config,
)

PUBLIC_SKILLS = (
    "antigravity-welcome",
    "api-brain-routing",
    "autonomous-launchd-cron",
    "bambu-h2d-ejection-slicer",
    "dfam-h2d-production",
    "editorial-lookbook-slides",
    "high-speed-text-triage",
    "macbook-ultra-cua",
    "strict-visual-qa",
)

BIN_SCRIPTS = (
    "agy-cron-ctl.sh",
    "agy-cron-dispatch.sh",
    "mac-freeze-guard",
)

API_BRAIN_CODE_FILES = (
    "server.py",
    "engine.py",
    "ledger.py",
    "telemetry.py",
    "tools_local.py",
    "stop_telemetry_hook.py",
    "test_api_brain.py",
    "README.md",
    "pyproject.toml",
    "requirements.lock",
)

ORCA_CODE_FILES = (
    "server.py",
    "opc_profiles.py",
    "conical_slicer.py",
    "test_orcaslicer.py",
    "README.md",
    "pyproject.toml",
    "requirements.lock",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest() -> dict:
    manifest_path = REPO_ROOT / "release-manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"Missing release-manifest.json at {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files") or {}
    if not files:
        raise RuntimeError("release-manifest.json contains no file checksums")
    for rel, expected in files.items():
        fp = REPO_ROOT / rel
        if not fp.exists():
            raise RuntimeError(f"Manifest file missing: {rel}")
        actual = sha256_file(fp)
        if actual != expected:
            raise RuntimeError(f"SHA-256 mismatch on {rel}: expected {expected}, got {actual}")
    return manifest


def find_python_311_plus() -> str:
    candidates = [
        shutil.which("python3"),
        "/opt/homebrew/bin/python3",
        "/usr/local/bin/python3",
        sys.executable,
    ]
    for cand in candidates:
        if not cand or not Path(cand).exists():
            continue
        out = subprocess.run(
            [cand, "-c", "import sys; print(sys.version_info >= (3, 11))"],
            capture_output=True,
            text=True,
            check=False,
        )
        if out.returncode == 0 and out.stdout.strip() == "True":
            return cand
    raise RuntimeError("Python >= 3.11 is required. Install via `brew install python@3.12`.")


def ensure_venv(server_dir: Path, requirements_lock: Path) -> Path:
    venv_dir = server_dir / ".venv"
    venv_py = venv_dir / "bin" / "python"
    uv_bin = shutil.which("uv")

    if not venv_py.exists():
        if uv_bin:
            subprocess.run([uv_bin, "venv", "--python", ">=3.11", str(venv_dir)], check=True)
        else:
            py = find_python_311_plus()
            subprocess.run([py, "-m", "venv", str(venv_dir)], check=True)

    if uv_bin:
        subprocess.run([uv_bin, "pip", "install", "--python", str(venv_py), "-r", str(requirements_lock)], check=True)
    else:
        subprocess.run([str(venv_py), "-m", "pip", "install", "-q", "-r", str(requirements_lock)], check=True)
    return venv_py


def live_api_brain_pids(home: Path) -> list[int]:
    target = str(home / ".gemini" / "config" / "mcp_servers" / "api-brain-mcp" / "server.py")
    res = subprocess.run(["pgrep", "-f", target], capture_output=True, text=True, check=False)
    pids = []
    for ln in (res.stdout or "").splitlines():
        ln = ln.strip()
        if ln.isdigit():
            pids.append(int(ln))
    return pids


def atomic_copy(src: Path, dst: Path, *, mode: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.autobot.{os.getpid()}.tmp"
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, dst)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def write_maintenance_locks(home: Path, reason: str, ttl_sec: int = 600) -> None:
    payload = json.dumps({
        "pid": os.getpid(),
        "expires_epoch": int(time.time()) + ttl_sec,
        "reason": reason,
    })
    for lock_path in (
        home / ".gemini" / "config" / "mcp_servers" / "api-brain-mcp" / "maintenance.lock",
        home / ".gemini" / "antigravity" / "cron_state" / "MAINTENANCE.lock",
    ):
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(payload, encoding="utf-8")


def clear_maintenance_locks(home: Path) -> None:
    for lock_path in (
        home / ".gemini" / "config" / "mcp_servers" / "api-brain-mcp" / "maintenance.lock",
        home / ".gemini" / "antigravity" / "cron_state" / "MAINTENANCE.lock",
    ):
        lock_path.unlink(missing_ok=True)


def release_state_dir(home: Path) -> Path:
    d = home / ".gemini" / "antigravity" / "stack-releases" / "latest"
    d.mkdir(parents=True, exist_ok=True)
    return d


def snapshot_rollback(home: Path, state_dir: Path, include_orcaslicer: bool) -> dict:
    rb = state_dir / "rollback"
    if rb.exists():
        shutil.rmtree(rb)
    rb.mkdir(parents=True, exist_ok=True)

    cfg_dir = home / ".gemini" / "config"
    api_live = cfg_dir / "mcp_servers" / "api-brain-mcp"
    orca_live = cfg_dir / "mcp_servers" / "orcaslicer-mcp"
    bin_live = home / ".local" / "bin"

    existed: dict[str, bool] = {}

    def snap(src: Path, rel: str) -> None:
        existed[rel] = src.exists()
        if src.exists():
            dst = rb / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)

    for fname in API_BRAIN_CODE_FILES:
        snap(api_live / fname, f"api-brain-mcp/{fname}")
    if include_orcaslicer:
        for fname in ORCA_CODE_FILES:
            snap(orca_live / fname, f"orcaslicer-mcp/{fname}")
    for bname in BIN_SCRIPTS:
        snap(bin_live / bname, f"bin/{bname}")
    for cfg in ("mcp_config.json", "hooks.json", "GEMINI.md"):
        snap(cfg_dir / cfg, f"config/{cfg}")
    for sk in PUBLIC_SKILLS:
        snap(cfg_dir / "skills" / sk, f"skills/{sk}")

    meta = {
        "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "version": (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(),
        "pre_cutover_api_brain_pids": live_api_brain_pids(home),
        "include_orcaslicer": include_orcaslicer,
        "existed": existed,
    }
    (state_dir / "deploy-state.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def do_preflight(self_cid: str) -> int:
    manifest = verify_manifest()
    print(f"[preflight] release-manifest.json verified ({len(manifest['files'])} files, version {manifest.get('version')}).")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "check_idle.py"), "--self-cid", self_cid],
        capture_output=True,
        text=True,
        check=False,
    )
    print(proc.stdout.strip())
    return proc.returncode


def do_prepare_and_cutover_code(args: argparse.Namespace) -> int:
    home = Path.home()
    cfg_dir = home / ".gemini" / "config"
    api_live = cfg_dir / "mcp_servers" / "api-brain-mcp"
    orca_live = cfg_dir / "mcp_servers" / "orcaslicer-mcp"
    bin_live = home / ".local" / "bin"

    manifest = verify_manifest()
    ver = manifest.get("version", "2.4.0")
    print(f"[install] Verified release-manifest.json for autobot-gemini v{ver}.")

    include_orcaslicer = bool(
        args.with_orcaslicer
        or Path("/Applications/OrcaSlicer.app").exists()
        or orca_live.exists()
    )

    state_dir = release_state_dir(home)
    meta = snapshot_rollback(home, state_dir, include_orcaslicer)
    print(f"[install] Rollback snapshot saved to {state_dir / 'rollback'} (pre_pids={meta['pre_cutover_api_brain_pids']}).")

    # 1. Bootstrap cua-driver (official signed binary) unless skipped
    if not args.skip_cua:
        cua_min = (manifest.get("cua_driver") or {}).get("min_version", "0.70.0")
        cmd = ["bash", str(SCRIPT_DIR / "bootstrap_cua_driver.sh"), "--mode", args.cua_mode, "--min-version", cua_min]
        if args.update_cua:
            cmd.append("--update")
        subprocess.run(cmd, check=True)

    # 2. Optional ripgrep acceleration
    if not args.skip_rg and not shutil.which("rg") and not Path("/opt/homebrew/bin/rg").exists():
        brew = shutil.which("brew") or "/opt/homebrew/bin/brew"
        if Path(brew).exists():
            env = dict(os.environ)
            env.update({
                "HOMEBREW_NO_AUTO_UPDATE": "1",
                "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK": "1",
                "HOMEBREW_NO_INSTALL_CLEANUP": "1",
                "HOMEBREW_NO_ENV_HINTS": "1",
            })
            subprocess.run([brew, "install", "--quiet", "ripgrep"], env=env, check=False)

    # 3. Bootstrap venvs & run offline staging pytest BEFORE touching live code
    api_src = REPO_ROOT / "mcp_servers" / "api-brain-mcp"
    orca_src = REPO_ROOT / "mcp_servers" / "orcaslicer-mcp"
    api_live.mkdir(parents=True, exist_ok=True)

    venv_py = Path(sys.executable)
    if not args.skip_venv:
        venv_py = ensure_venv(api_live, api_src / "requirements.lock")
        if include_orcaslicer:
            orca_live.mkdir(parents=True, exist_ok=True)
            ensure_venv(orca_live, orca_src / "requirements.lock")

    # Syntax-check all Python files in repo staging (via ast.parse — zero __pycache__ pollution)
    for fname in API_BRAIN_CODE_FILES:
        if fname.endswith(".py"):
            fp = api_src / fname
            ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
    if include_orcaslicer:
        for fname in ORCA_CODE_FILES:
            if fname.endswith(".py"):
                fp = orca_src / fname
                ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))

    if not args.skip_tests:
        env = dict(os.environ)
        env["API_BRAIN_DB_PATH"] = str(state_dir / "stage_test_ledger.db")
        env["API_BRAIN_CHECKPOINTS_DIR"] = str(state_dir / "stage_test_ckpts")
        env["API_BRAIN_JOBS_DIR"] = str(state_dir / "stage_test_jobs")
        env["API_BRAIN_GEMINI_API_KEY"] = "dummy-staging-key"
        subprocess.run(
            [str(venv_py), "-m", "pytest", "-q", "-p", "no:cacheprovider", str(api_src / "test_api_brain.py")],
            cwd=str(api_src),
            env=env,
            check=True,
        )
        for p in state_dir.glob("stage_test_*"):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)

    # 4. Prepare merged mcp_config.json and hooks.json in memory before locking
    merged_mcp = merge_mcp_config(
        cfg_dir / "mcp_config.json",
        REPO_ROOT / "templates" / "mcp_config.fragment.json",
        home=home,
        include_orcaslicer=include_orcaslicer,
        cua_mode=args.cua_mode,
    )
    merged_hooks = merge_hooks_config(
        cfg_dir / "hooks.json",
        REPO_ROOT / "templates" / "hooks.fragment.json",
        home=home,
    )

    # 5. Engage maintenance locks and perform atomic swaps
    write_maintenance_locks(home, f"autobot-gemini v{ver} cutover")

    for fname in API_BRAIN_CODE_FILES:
        mode = 0o755 if fname in {"server.py", "stop_telemetry_hook.py"} else 0o644
        atomic_copy(api_src / fname, api_live / fname, mode=mode)

    if include_orcaslicer:
        for fname in ORCA_CODE_FILES:
            mode = 0o755 if fname == "server.py" else 0o644
            atomic_copy(orca_src / fname, orca_live / fname, mode=mode)

    for bname in BIN_SCRIPTS:
        atomic_copy(REPO_ROOT / "bin" / bname, bin_live / bname, mode=0o755)

    atomic_write_text(cfg_dir / "mcp_config.json", json.dumps(merged_mcp, indent=2) + "\n", mode=0o600)
    atomic_write_text(cfg_dir / "hooks.json", json.dumps(merged_hooks, indent=2) + "\n", mode=0o644)

    # Update deploy-state with post-swap server.py mtime
    meta["code_cutover_mtime"] = (api_live / "server.py").stat().st_mtime
    meta["needs_restart"] = bool(meta["pre_cutover_api_brain_pids"])
    (state_dir / "deploy-state.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    print(f"[install] STAGE-1 ATOMIC CODE SWAP COMPLETE (v{ver}, orcaslicer={include_orcaslicer}).")
    if meta["needs_restart"]:
        print("[install] NEXT: Restart `api-brain` via Antigravity Customizations -> MCP Servers -> api-brain -> Restart, then run `--cutover-docs`.")
    else:
        print("[install] Fresh install (no prior api-brain PID). Run `--cutover-docs` immediately.")
    return 0


def do_cutover_docs(args: argparse.Namespace) -> int:
    home = Path.home()
    cfg_dir = home / ".gemini" / "config"
    api_live = cfg_dir / "mcp_servers" / "api-brain-mcp"
    state_dir = release_state_dir(home)
    state_file = state_dir / "deploy-state.json"

    if not state_file.exists():
        raise RuntimeError(f"Missing deploy-state.json at {state_file}; run --prepare-and-cutover-code first.")
    meta = json.loads(state_file.read_text(encoding="utf-8"))

    # Fail-closed restart verification on upgrades
    if meta.get("needs_restart") and not args.skip_restart_check:
        pre_pids = set(meta.get("pre_cutover_api_brain_pids") or [])
        cur_pids = live_api_brain_pids(home)
        if not cur_pids:
            raise RuntimeError("FAIL-CLOSED: No running api-brain server.py found after upgrade restart.")
        if any(p in pre_pids for p in cur_pids):
            raise RuntimeError(f"FAIL-CLOSED: Pre-cutover api-brain PID still running ({cur_pids}). Restart MCP server first.")
        lstart = subprocess.check_output(["ps", "-o", "lstart=", "-p", str(cur_pids[0])], text=True).strip()
        proc_dt = datetime.datetime.strptime(lstart, "%a %b %d %H:%M:%S %Y")
        srv_mtime = (api_live / "server.py").stat().st_mtime
        if proc_dt.timestamp() < srv_mtime - 2.0:
            raise RuntimeError(f"FAIL-CLOSED: api-brain PID {cur_pids[0]} started ({proc_dt}) before server.py mtime.")
        print(f"[cutover-docs] Verified fresh api-brain PID {cur_pids[0]} started at {lstart}.")

    # Atomically merge GEMINI.md managed block
    gemini_dst = cfg_dir / "GEMINI.md"
    existing_md = gemini_dst.read_text(encoding="utf-8") if gemini_dst.exists() else ""
    managed_block = (REPO_ROOT / "templates" / "GEMINI.managed-block.md").read_text(encoding="utf-8")
    merged_md = merge_gemini_md(existing_md, managed_block)
    atomic_write_text(gemini_dst, merged_md, mode=0o644)

    # Atomically install/refresh all public skills via staging copy + rename
    skills_dst_root = cfg_dir / "skills"
    skills_dst_root.mkdir(parents=True, exist_ok=True)
    for sk in PUBLIC_SKILLS:
        src_sk = REPO_ROOT / "skills" / sk
        if not src_sk.is_dir():
            continue
        dst_sk = skills_dst_root / sk
        tmp_sk = skills_dst_root / f".{sk}.autobot.{os.getpid()}.tmp"
        old_sk = skills_dst_root / f".{sk}.autobot.{os.getpid()}.old"
        if tmp_sk.exists():
            shutil.rmtree(tmp_sk)
        if old_sk.exists():
            shutil.rmtree(old_sk)
        shutil.copytree(src_sk, tmp_sk)
        if dst_sk.exists():
            os.replace(dst_sk, old_sk)
        os.replace(tmp_sk, dst_sk)
        if old_sk.exists():
            shutil.rmtree(old_sk, ignore_errors=True)

    clear_maintenance_locks(home)
    print(f"[cutover-docs] Lockstep GEMINI.md + {len(PUBLIC_SKILLS)} skills activated cleanly. Maintenance locks lifted.")
    return 0


def do_rollback(args: argparse.Namespace) -> int:
    home = Path.home()
    cfg_dir = home / ".gemini" / "config"
    api_live = cfg_dir / "mcp_servers" / "api-brain-mcp"
    orca_live = cfg_dir / "mcp_servers" / "orcaslicer-mcp"
    bin_live = home / ".local" / "bin"
    state_dir = release_state_dir(home)
    rb = state_dir / "rollback"
    state_file = state_dir / "deploy-state.json"

    if args.unlock and not args.rollback:
        clear_maintenance_locks(home)
        print("[rollback] Maintenance locks cleared.")
        return 0

    if not state_file.exists() or not rb.exists():
        raise RuntimeError(f"No rollback snapshot found at {rb}")
    meta = json.loads(state_file.read_text(encoding="utf-8"))
    existed: dict[str, bool] = meta.get("existed") or {}

    write_maintenance_locks(home, "autobot-gemini rollback")

    def restore_file(rel: str, dst: Path, mode: int) -> None:
        src = rb / rel
        if existed.get(rel) and src.exists():
            atomic_copy(src, dst, mode=mode)
        elif not existed.get(rel) and dst.exists():
            dst.unlink(missing_ok=True)

    for fname in API_BRAIN_CODE_FILES:
        mode = 0o755 if fname in {"server.py", "stop_telemetry_hook.py"} else 0o644
        restore_file(f"api-brain-mcp/{fname}", api_live / fname, mode)
    if meta.get("include_orcaslicer"):
        for fname in ORCA_CODE_FILES:
            mode = 0o755 if fname == "server.py" else 0o644
            restore_file(f"orcaslicer-mcp/{fname}", orca_live / fname, mode)
    for bname in BIN_SCRIPTS:
        restore_file(f"bin/{bname}", bin_live / bname, 0o755)
    restore_file("config/mcp_config.json", cfg_dir / "mcp_config.json", 0o600)
    restore_file("config/hooks.json", cfg_dir / "hooks.json", 0o644)
    restore_file("config/GEMINI.md", cfg_dir / "GEMINI.md", 0o644)

    for sk in PUBLIC_SKILLS:
        rel = f"skills/{sk}"
        dst_sk = cfg_dir / "skills" / sk
        src_sk = rb / rel
        if existed.get(rel) and src_sk.exists():
            if dst_sk.exists():
                shutil.rmtree(dst_sk)
            shutil.copytree(src_sk, dst_sk)
        elif not existed.get(rel) and dst_sk.exists():
            shutil.rmtree(dst_sk)

    if args.unlock:
        clear_maintenance_locks(home)
        print("[rollback] Restored pre-upgrade snapshot atomically and lifted maintenance locks.")
    else:
        print("[rollback] Restored pre-upgrade snapshot atomically. Maintenance locks REMAIN ENGAGED until `--unlock` after restart.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="autobot-gemini two-phase atomic installer, upgrader & rollback tool")
    ap.add_argument("--preflight", action="store_true", help="Run manifest checksum + 5-source idle check")
    ap.add_argument("--prepare-and-cutover-code", action="store_true", help="Stage, verify, and atomically cut over code/configs")
    ap.add_argument("--cutover-docs", action="store_true", help="Verify MCP restart and atomically cut over GEMINI.md + skills")
    ap.add_argument("--rollback", action="store_true", help="Atomically restore pre-upgrade snapshot")
    ap.add_argument("--unlock", action="store_true", help="Clear maintenance locks (standalone or with --rollback)")
    ap.add_argument("--self-cid", default=os.environ.get("ANTIGRAVITY_CONVERSATION_ID", ""), help="Current Antigravity conversation ID")
    ap.add_argument("--cua-mode", choices=("standard", "unrestricted"), default="standard", help="CUA driver permission mode for fresh installs")
    ap.add_argument("--with-orcaslicer", action="store_true", help="Force-enable orcaslicer MCP even if OrcaSlicer.app is not yet installed")
    ap.add_argument("--update-cua", action="store_true", help="Force-run cua-driver update --apply")
    ap.add_argument("--skip-cua", action="store_true", help="Skip cua-driver bootstrap (CI / clean-room testing)")
    ap.add_argument("--skip-venv", action="store_true", help="Skip venv creation/pip install (CI / clean-room testing)")
    ap.add_argument("--skip-rg", action="store_true", help="Skip ripgrep brew install")
    ap.add_argument("--skip-tests", action="store_true", help="Skip staging pytest run")
    ap.add_argument("--skip-restart-check", action="store_true", help="Skip PID restart check during CI / fresh testing")
    args = ap.parse_args()

    if args.preflight:
        return do_preflight(args.self_cid)
    if args.prepare_and_cutover_code:
        return do_prepare_and_cutover_code(args)
    if args.cutover_docs:
        return do_cutover_docs(args)
    if args.rollback or args.unlock:
        return do_rollback(args)

    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
