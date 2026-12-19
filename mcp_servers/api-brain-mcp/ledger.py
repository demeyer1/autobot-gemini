"""SQLite daily spend ledger, throttling state machine, session pins, and macOS Keychain helper for api-brain."""

from __future__ import annotations

import contextlib
import getpass
import math
import os
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

def _resolve_local_tz() -> Any:
    env_tz = os.environ.get("API_BRAIN_TZ", "").strip()
    if env_tz:
        with contextlib.suppress(Exception):
            return ZoneInfo(env_tz)
    with contextlib.suppress(Exception):
        sys_tz = datetime.now().astimezone().tzinfo
        if sys_tz is not None:
            return sys_tz
    return timezone.utc


def default_state_dir() -> Path:
    """Return writable default state dir (XDG/user data when installed as a wheel/uvx, else co-located)."""
    here = Path(__file__).resolve().parent
    if "site-packages" in here.parts or "dist-packages" in here.parts:
        xdg = (os.environ.get("XDG_DATA_HOME") or "").strip()
        base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
        return base / "autobot-api-brain"
    return here


LOCAL_TZ = _resolve_local_tz()
KEYCHAIN_SERVICE = "antigravity-api-brain-gemini"
SECURITY_BIN = "/usr/bin/security"
DEFAULT_DB_PATH = default_state_dir() / "spend_ledger.db"

DEFAULT_DAILY_LIMIT_USD = 10.00
DEFAULT_FLEX_THRESHOLD_PCT = 0.80  # Auto-shift Standard -> Flex (-50%) at 80%
KEYCHAIN_TIMEOUT_SEC = 5.0
KEYCHAIN_CACHE_TTL_SEC = 60.0
VALID_SESSION_MODES = frozenset({"full", "plan", "verify"})

_KEYCHAIN_CACHE: dict[str, Any] = {"key": None, "expires_mono": 0.0}

# Official Google Gemini Developer API pricing (USD per 1M tokens, Dec 2026)
# Format: model_id -> tier -> (uncached_input, cached_input, output_incl_thinking)
PRICING_PER_1M: dict[str, dict[str, tuple[float, float, float]]] = {
    "gemini-4-neon": {
        "standard": (3.00, 0.15, 15.00),
        "flex": (1.50, 0.075, 7.50),
    },
    "gemini-4-carbon": {
        "standard": (4.00, 0.20, 20.00),
        "flex": (2.00, 0.10, 10.00),
    },
    "gemini-3-pro-image": {
        "standard": (2.00, 0.20, 120.00),
        "flex": (1.00, 0.10, 60.00),
    },
    "gemini-3.1-flash-image": {
        "standard": (0.50, 0.05, 60.00),
        "flex": (0.25, 0.025, 30.00),
    },
}

MODEL_PROFILES: dict[str, dict[str, str]] = {
    "neon_xhigh": {
        "model_id": "gemini-4-neon",
        "thinking_level": "xhigh",
        "label": "Neon XHigh",
    },
    "carbon_high": {
        "model_id": "gemini-4-carbon",
        "thinking_level": "high",
        "label": "Carbon High",
    },
}


def resolve_model_profile(alias: str) -> dict[str, str]:
    key = (alias or "neon_xhigh").strip().lower().replace("-", "_").replace(" ", "_")
    if key in ("neon", "neon_xhigh", "neon_extra_high", "api", "default", "xhigh"):
        return MODEL_PROFILES["neon_xhigh"]
    if key in ("carbon", "carbon_high", "deep", "audit"):
        return MODEL_PROFILES["carbon_high"]
    raise ValueError(f"Unsupported model profile '{alias}'. Choose 'neon_xhigh' or 'carbon_high'.")


def canonical_model_alias(alias: str) -> str:
    profile = resolve_model_profile(alias)
    return "carbon_high" if profile["model_id"] == "gemini-4-carbon" else "neon_xhigh"


def normalize_service_tier(service_tier: str | None) -> str:
    key = (service_tier or "auto").strip().lower()
    if key in ("", "auto"):
        return "auto"
    if key == "flex":
        return "flex"
    if key in ("standard", "std"):
        return "standard"
    raise ValueError(f"Unsupported service_tier '{service_tier}'. Choose 'auto', 'flex', or 'standard'.")


def local_today_str(now: datetime | None = None) -> str:
    dt = now or datetime.now(LOCAL_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d")


def compute_turn_cost_usd(
    model_id: str,
    tier: str,
    prompt_tokens: int,
    cached_tokens: int,
    candidates_tokens: int,
    thoughts_tokens: int,
    total_tokens: int = 0,
    tool_use_prompt_tokens: int = 0,
) -> tuple[float, int, int, int]:
    """Return (cost_usd, uncached_in, cached_in, billed_out_incl_thinking)."""
    tier_key = "flex" if tier == "flex" else "standard"
    rates = PRICING_PER_1M.get(model_id, PRICING_PER_1M["gemini-4-neon"])[tier_key]
    p_in, p_cache, p_out = rates

    cached_in = max(0, int(cached_tokens or 0))
    prompt_tot = max(0, int(prompt_tokens or 0))
    tool_prompt = max(0, int(tool_use_prompt_tokens or 0))
    uncached_in = max(0, prompt_tot - cached_in) + tool_prompt

    cand = max(0, int(candidates_tokens or 0))
    th = max(0, int(thoughts_tokens or 0))
    # Defensively detect whether candidates_tokens already includes thoughts_tokens
    in_tot = prompt_tot + tool_prompt
    if total_tokens and th > 0 and (in_tot + cand) >= total_tokens and (in_tot + cand + th) > total_tokens:
        billed_out = cand
    else:
        billed_out = cand + th

    cost = (uncached_in * p_in + cached_in * p_cache + billed_out * p_out) / 1_000_000.0
    return (cost, uncached_in, cached_in, billed_out)


@dataclass
class ThrottleDecision:
    allowed: bool
    tier: str  # "standard" | "flex" | "ultra_fallback"
    day_local: str
    spent_today_usd: float
    base_limit_usd: float
    bump_today_usd: float
    effective_limit_usd: float
    pct_used: float
    flex_threshold_pct: float
    remaining_usd: float


class SpendLedger:
    def __init__(self, db_path: Path | str | None = None) -> None:
        env_path = os.environ.get("API_BRAIN_DB_PATH")
        self.db_path = Path(db_path or env_path or DEFAULT_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _chmod_db_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(str(self.db_path), timeout=10.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA busy_timeout = 10000;")
            with con:
                yield con
        finally:
            con.close()
            self._chmod_db_files()

    def _init_db(self) -> None:
        with self._connect() as con:
            con.execute("PRAGMA journal_mode = WAL;")
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daily_bumps (
                    day_local TEXT PRIMARY KEY,
                    bump_usd REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS api_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    day_local TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    turn_idx INTEGER NOT NULL,
                    model_id TEXT NOT NULL,
                    thinking_level TEXT NOT NULL,
                    service_tier TEXT NOT NULL,
                    uncached_in_tokens INTEGER NOT NULL,
                    cached_in_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    thoughts_tokens INTEGER NOT NULL,
                    cost_usd REAL NOT NULL,
                    task_preview TEXT NOT NULL DEFAULT '',
                    conversation_id TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS session_pins (
                    conversation_id TEXT PRIMARY KEY,
                    model_alias TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'full',
                    service_tier TEXT NOT NULL DEFAULT 'auto',
                    updated_at_utc TEXT NOT NULL
                );
                """
            )
            cols = {r["name"] for r in con.execute("PRAGMA table_info(api_calls)").fetchall()}
            if "conversation_id" not in cols:
                con.execute("ALTER TABLE api_calls ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';")
            con.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_api_calls_day ON api_calls(day_local);
                CREATE INDEX IF NOT EXISTS idx_api_calls_task ON api_calls(task_id);
                CREATE INDEX IF NOT EXISTS idx_api_calls_ts ON api_calls(ts_utc);
                CREATE INDEX IF NOT EXISTS idx_api_calls_conv_ts ON api_calls(conversation_id, ts_utc);
                """
            )
            con.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES ('global_daily_limit_usd', ?)",
                (str(DEFAULT_DAILY_LIMIT_USD),),
            )
            con.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES ('flex_threshold_pct', ?)",
                (str(DEFAULT_FLEX_THRESHOLD_PCT),),
            )
            try:
                con.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except sqlite3.Error:
                pass

    def checkpoint_wal(self, mode: str = "TRUNCATE") -> tuple[int, int, int] | None:
        m = (mode or "TRUNCATE").strip().upper()
        if m not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
            raise ValueError(f"Unsupported WAL checkpoint mode '{mode}'.")
        with self._connect() as con:
            row = con.execute(f"PRAGMA wal_checkpoint({m});").fetchone()
            return (int(row[0]), int(row[1]), int(row[2])) if row else None

    def get_setting_float(self, key: str, default: float) -> float:
        with self._connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            val = float(row["value"])
            return val if math.isfinite(val) else default

    def set_global_daily_limit(self, limit_usd: float) -> float:
        if not math.isfinite(limit_usd) or limit_usd <= 0:
            raise ValueError("Daily limit must be a finite number > 0.")
        with self._connect() as con:
            con.execute(
                "INSERT INTO settings(key, value) VALUES ('global_daily_limit_usd', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"{limit_usd:.4f}",),
            )
        return limit_usd

    def set_flex_threshold(self, pct: float) -> float:
        if not math.isfinite(pct) or not (0.05 <= pct <= 1.0):
            raise ValueError("Flex threshold must be between 0.05 and 1.0.")
        with self._connect() as con:
            con.execute(
                "INSERT INTO settings(key, value) VALUES ('flex_threshold_pct', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"{pct:.4f}",),
            )
        return pct

    def bump_today(self, delta_usd: float, day: str | None = None) -> float:
        if not math.isfinite(delta_usd) or delta_usd == 0:
            raise ValueError("Bump amount must be a finite non-zero number.")
        d = day or local_today_str()
        with self._connect() as con:
            row = con.execute("SELECT bump_usd FROM daily_bumps WHERE day_local = ?", (d,)).fetchone()
            current = float(row["bump_usd"]) if row else 0.0
            new_bump = max(0.0, current + float(delta_usd))
            con.execute(
                "INSERT INTO daily_bumps(day_local, bump_usd) VALUES (?, ?) "
                "ON CONFLICT(day_local) DO UPDATE SET bump_usd = excluded.bump_usd",
                (d, new_bump),
            )
            return new_bump

    def get_today_bump(self, day: str | None = None) -> float:
        d = day or local_today_str()
        with self._connect() as con:
            row = con.execute("SELECT bump_usd FROM daily_bumps WHERE day_local = ?", (d,)).fetchone()
            return float(row["bump_usd"]) if row else 0.0

    def get_spent_today(self, day: str | None = None) -> float:
        d = day or local_today_str()
        with self._connect() as con:
            row = con.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM api_calls WHERE day_local = ?",
                (d,),
            ).fetchone()
            return float(row["total"]) if row else 0.0

    def decide_tier(self, day: str | None = None, service_tier: str = "auto") -> ThrottleDecision:
        d = day or local_today_str()
        req_tier = normalize_service_tier(service_tier)
        with self._connect() as con:
            settings_rows = con.execute(
                "SELECT key, value FROM settings WHERE key IN ('global_daily_limit_usd', 'flex_threshold_pct')"
            ).fetchall()
            settings_map = {str(r["key"]): str(r["value"]) for r in settings_rows}
            try:
                raw_limit = float(settings_map.get("global_daily_limit_usd", DEFAULT_DAILY_LIMIT_USD))
                base_limit = raw_limit if math.isfinite(raw_limit) else DEFAULT_DAILY_LIMIT_USD
            except (TypeError, ValueError):
                base_limit = DEFAULT_DAILY_LIMIT_USD
            try:
                raw_flex = float(settings_map.get("flex_threshold_pct", DEFAULT_FLEX_THRESHOLD_PCT))
                flex_pct = raw_flex if math.isfinite(raw_flex) else DEFAULT_FLEX_THRESHOLD_PCT
            except (TypeError, ValueError):
                flex_pct = DEFAULT_FLEX_THRESHOLD_PCT

            bump_row = con.execute("SELECT bump_usd FROM daily_bumps WHERE day_local = ?", (d,)).fetchone()
            bump = float(bump_row["bump_usd"]) if bump_row else 0.0

            spent_row = con.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM api_calls WHERE day_local = ?",
                (d,),
            ).fetchone()
            spent = float(spent_row["total"]) if spent_row else 0.0

        eff_limit = base_limit + bump
        pct = spent / eff_limit if eff_limit > 0 else 1.0
        remaining = max(0.0, eff_limit - spent)

        if spent >= eff_limit - 1e-9:
            allowed = False
            tier = "ultra_fallback"
        elif req_tier == "flex":
            allowed = True
            tier = "flex"
        elif req_tier == "standard":
            allowed = True
            tier = "standard"
        elif pct >= flex_pct - 1e-9:
            allowed = True
            tier = "flex"
        else:
            allowed = True
            tier = "standard"

        return ThrottleDecision(
            allowed=allowed,
            tier=tier,
            day_local=d,
            spent_today_usd=spent,
            base_limit_usd=base_limit,
            bump_today_usd=bump,
            effective_limit_usd=eff_limit,
            pct_used=pct,
            flex_threshold_pct=flex_pct,
            remaining_usd=remaining,
        )

    def record_call(
        self,
        *,
        task_id: str,
        turn_idx: int,
        model_id: str,
        thinking_level: str,
        service_tier: str,
        uncached_in_tokens: int,
        cached_in_tokens: int,
        output_tokens: int,
        thoughts_tokens: int,
        cost_usd: float,
        task_preview: str = "",
        day: str | None = None,
        conversation_id: str = "",
    ) -> None:
        d = day or local_today_str()
        now_utc = datetime.now(timezone.utc).isoformat()
        cid = (conversation_id or "").strip()
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO api_calls(
                    ts_utc, day_local, task_id, turn_idx, model_id, thinking_level,
                    service_tier, uncached_in_tokens, cached_in_tokens, output_tokens,
                    thoughts_tokens, cost_usd, task_preview, conversation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_utc,
                    d,
                    task_id,
                    int(turn_idx),
                    model_id,
                    thinking_level,
                    service_tier,
                    int(uncached_in_tokens),
                    int(cached_in_tokens),
                    int(output_tokens),
                    int(thoughts_tokens),
                    float(cost_usd),
                    task_preview[:160],
                    cid,
                ),
            )

    def set_session_pin(
        self,
        conversation_id: str,
        *,
        model_alias: str = "neon_xhigh",
        mode: str = "full",
        service_tier: str = "auto",
    ) -> dict[str, str]:
        cid = (conversation_id or "").strip()
        if not cid:
            raise ValueError("conversation_id is required for session pinning.")
        canon_model = canonical_model_alias(model_alias)
        m = (mode or "full").strip().lower()
        if m not in VALID_SESSION_MODES:
            raise ValueError(f"Unsupported mode '{mode}'. Choose 'full', 'plan', or 'verify'.")
        tier = normalize_service_tier(service_tier)
        now_utc = datetime.now(timezone.utc).isoformat()
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO session_pins(conversation_id, model_alias, mode, service_tier, updated_at_utc)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    model_alias = excluded.model_alias,
                    mode = excluded.mode,
                    service_tier = excluded.service_tier,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (cid, canon_model, m, tier, now_utc),
            )
        return {
            "conversation_id": cid,
            "model_alias": canon_model,
            "mode": m,
            "service_tier": tier,
            "updated_at_utc": now_utc,
        }

    def clear_session_pin(self, conversation_id: str) -> bool:
        cid = (conversation_id or "").strip()
        if not cid:
            return False
        with self._connect() as con:
            cur = con.execute("DELETE FROM session_pins WHERE conversation_id = ?", (cid,))
            return cur.rowcount > 0

    def get_session_pin(self, conversation_id: str) -> dict[str, str] | None:
        cid = (conversation_id or "").strip()
        if not cid:
            return None
        with self._connect() as con:
            row = con.execute(
                "SELECT conversation_id, model_alias, mode, service_tier, updated_at_utc "
                "FROM session_pins WHERE conversation_id = ?",
                (cid,),
            ).fetchone()
            return dict(row) if row else None

    def recent_summary(self, day: str | None = None, limit: int = 8, conversation_id: str = "") -> dict[str, Any]:
        d = day or local_today_str()
        dec = self.decide_tier(d)
        cid = (conversation_id or "").strip()
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT task_id, MIN(ts_utc) AS started, model_id, thinking_level,
                       COUNT(*) AS turns,
                       SUM(uncached_in_tokens) AS uncached_in,
                       SUM(cached_in_tokens) AS cached_in,
                       SUM(output_tokens) AS out_tok,
                       SUM(thoughts_tokens) AS think_tok,
                       SUM(cost_usd) AS cost_usd,
                       MAX(task_preview) AS preview
                FROM api_calls
                WHERE day_local = ?
                GROUP BY task_id
                ORDER BY started DESC
                LIMIT ?
                """,
                (d, limit),
            ).fetchall()
            month_prefix = d[:7]
            m_row = con.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS total FROM api_calls WHERE day_local LIKE ?",
                (f"{month_prefix}%",),
            ).fetchone()
            month_spend = float(m_row["total"]) if m_row else 0.0
            pin_row = (
                con.execute(
                    "SELECT conversation_id, model_alias, mode, service_tier, updated_at_utc "
                    "FROM session_pins WHERE conversation_id = ?",
                    (cid,),
                ).fetchone()
                if cid
                else None
            )

        return {
            "day_local": dec.day_local,
            "spent_today_usd": round(dec.spent_today_usd, 4),
            "base_daily_limit_usd": round(dec.base_limit_usd, 2),
            "today_bump_usd": round(dec.bump_today_usd, 2),
            "effective_daily_limit_usd": round(dec.effective_limit_usd, 2),
            "pct_used": round(dec.pct_used * 100.0, 1),
            "flex_threshold_pct": round(dec.flex_threshold_pct * 100.0, 0),
            "active_tier": dec.tier,
            "remaining_today_usd": round(dec.remaining_usd, 4),
            "month_spend_usd": round(month_spend, 4),
            "keychain_key_configured": has_api_key(),
            "session_pin": dict(pin_row) if pin_row else None,
            "recent_tasks_today": [dict(r) for r in rows],
        }


def _current_macos_user() -> str:
    env_user = (os.environ.get("USER") or "").strip()
    if env_user:
        return env_user
    try:
        return getpass.getuser()
    except Exception:
        return ""


def clear_api_key_cache() -> None:
    _KEYCHAIN_CACHE["key"] = None
    _KEYCHAIN_CACHE["expires_mono"] = 0.0


def get_api_key() -> str | None:
    """Retrieve Gemini API key securely from macOS Keychain (or env override) with bounded timeout & TTL cache."""
    env_key = os.environ.get("API_BRAIN_GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if env_key and env_key.strip():
        return env_key.strip()

    now_mono = time.monotonic()
    cached_key = _KEYCHAIN_CACHE.get("key")
    if cached_key and now_mono < float(_KEYCHAIN_CACHE.get("expires_mono") or 0.0):
        return str(cached_key)

    user = _current_macos_user()
    cmd = [SECURITY_BIN, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"]
    if user:
        cmd[2:2] = ["-a", user]
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=KEYCHAIN_TIMEOUT_SEC,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode == 0 and res.stdout.strip():
        val = res.stdout.strip()
        _KEYCHAIN_CACHE["key"] = val
        _KEYCHAIN_CACHE["expires_mono"] = time.monotonic() + KEYCHAIN_CACHE_TTL_SEC
        return val
    return None


def has_api_key() -> bool:
    return bool(get_api_key())


def store_api_key_in_keychain(api_key: str) -> None:
    """Persist API key securely into macOS Keychain without touching disk."""
    key = api_key.strip()
    if not key:
        raise ValueError("API key cannot be empty.")
    user = _current_macos_user() or os.getlogin()
    # Delete existing entry if present, then add cleanly
    subprocess.run(
        [SECURITY_BIN, "delete-generic-password", "-a", user, "-s", KEYCHAIN_SERVICE],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=KEYCHAIN_TIMEOUT_SEC,
    )
    res = subprocess.run(
        [SECURITY_BIN, "add-generic-password", "-a", user, "-s", KEYCHAIN_SERVICE, "-w", key, "-U"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=KEYCHAIN_TIMEOUT_SEC,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to save API key to macOS Keychain (exit {res.returncode}).")
    _KEYCHAIN_CACHE["key"] = key
    _KEYCHAIN_CACHE["expires_mono"] = time.monotonic() + KEYCHAIN_CACHE_TTL_SEC
