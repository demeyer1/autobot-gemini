"""Unified end-of-turn Ultra + Paid API telemetry reader and footer formatter."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ledger import SpendLedger, ThrottleDecision, local_today_str

APP_DATA_DIRS = (
    Path.home() / ".gemini" / "antigravity",
    Path.home() / ".gemini" / "antigravity-cli",
    Path.home() / ".gemini" / "antigravity-ide",
)

CUA_SUBAGENT_MARKERS = (
    "[API_BRAIN_CUA_SUBAGENT]",
    "focused Computer-Use (CUA) UI subtask on behalf of the API Brain",
)

_TASK_ID_IN_OUTPUT_RE = re.compile(r'"(?:task_id|job_id)"\s*:\s*"([A-Za-z0-9_-]{6,64})"')


def fmt_tok(n: int) -> str:
    n = max(0, int(n or 0))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _transcript_is_cua_subagent(tp: Path) -> bool:
    """Return True if transcript begins with an api-brain delegated CUA subagent prompt."""
    try:
        if not tp.exists() or not tp.is_file():
            return False
        bytes_read = 0
        with tp.open("r", encoding="utf-8", errors="replace") as f:
            for idx, ln in enumerate(f):
                if idx >= 10 or bytes_read > 24_576:
                    break
                bytes_read += len(ln)
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                except Exception:
                    continue
                if obj.get("type") == "USER_INPUT":
                    content = str(obj.get("content") or "")
                    if any(marker in content for marker in CUA_SUBAGENT_MARKERS):
                        return True
                    return False
    except OSError:
        return False
    return False


def has_trailing_usage_footer(text: str) -> bool:
    """Return True iff the final 3 non-empty lines contain a standalone `[Usage | ...]` footer."""
    if not text:
        return False
    non_empty = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not non_empty:
        return False
    for line in reversed(non_empty[-3:]):
        cleaned = line.strip(" \t`*_-~>\"'")
        if cleaned.startswith("[Usage |") and cleaned.endswith("]"):
            return True
    return False


def is_child_or_worker_conversation(conversation_id: str, transcript_path: str = "") -> bool:
    """Return True if conversation_id is a child subagent, swarm/workflow worker, or delegated CUA subagent."""
    if transcript_path:
        tp_arg = Path(transcript_path).expanduser()
        if _transcript_is_cua_subagent(tp_arg):
            return True

    cid = (conversation_id or "").strip()
    if not cid:
        return False

    # Inspect on-disk transcript for CUA subagent markers first
    for base in APP_DATA_DIRS:
        cand_tp = base / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        if cand_tp.exists() and _transcript_is_cua_subagent(cand_tp):
            return True

    for base in APP_DATA_DIRS:
        db = base / "conversation_summaries.db"
        if not db.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)) as con:
                cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
                select_cols = ["parent_conversation_id", "nesting_depth", "agent_name"]
                has_source = "source" in cols
                has_preview = "preview" in cols
                if has_source:
                    select_cols.append("source")
                if has_preview:
                    select_cols.append("preview")
                row = con.execute(
                    f"SELECT {', '.join(select_cols)} FROM conversation_summaries WHERE conversation_id = ?",
                    (cid,),
                ).fetchone()
            if row:
                parent_id, depth, agent_name = row[0], row[1], row[2]
                offset = 3
                source_val = str(row[offset] or "") if has_source else ""
                if has_source:
                    offset += 1
                preview_val = str(row[offset] or "") if has_preview else ""
                if (
                    (parent_id and str(parent_id).strip())
                    or (int(depth or 0) > 0)
                    or (agent_name and str(agent_name).strip())
                ):
                    return True
                if any(marker in preview_val for marker in CUA_SUBAGENT_MARKERS):
                    return True
                if base.name == "antigravity-cli" and source_val == "CORTEX_TRAJECTORY_SOURCE_CLI":
                    cand_tp = base / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
                    if _transcript_is_cua_subagent(cand_tp):
                        return True
                return False
        except Exception:
            continue
    return False


def resolve_transcript_path(transcript_path: str = "", conversation_id: str = "") -> Path | None:
    if transcript_path:
        p = Path(transcript_path).expanduser()
        if p.exists():
            return p
    cid = (conversation_id or "").strip()
    if cid:
        for base in APP_DATA_DIRS:
            cand = base / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            if cand.exists():
                return cand
    # Auto-detect newest root conversation transcript across app data dirs,
    # preferring GUI/IDE roots over antigravity-cli and excluding all child/CUA subagents.
    best_gui_path: Path | None = None
    best_gui_mtime = -1.0
    best_cli_path: Path | None = None
    best_cli_mtime = -1.0
    for base in APP_DATA_DIRS:
        brain = base / "brain"
        if not brain.is_dir():
            continue
        is_cli = base.name == "antigravity-cli"
        for cand in brain.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                mt = cand.stat().st_mtime
                cand_cid = cand.parents[2].name
                if is_cli:
                    if mt <= best_cli_mtime:
                        continue
                    if is_child_or_worker_conversation(cand_cid, transcript_path=str(cand)):
                        continue
                    best_cli_mtime = mt
                    best_cli_path = cand
                else:
                    if mt <= best_gui_mtime:
                        continue
                    if is_child_or_worker_conversation(cand_cid, transcript_path=str(cand)):
                        continue
                    best_gui_mtime = mt
                    best_gui_path = cand
            except OSError:
                continue
    if best_gui_path is not None:
        return best_gui_path
    return best_cli_path


def _parse_iso_ts(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _child_ids_for_root(root_cid: str) -> list[tuple[Path, str]]:
    """Find child conversation transcript paths belonging to root_cid."""
    if not root_cid:
        return []
    out: list[tuple[Path, str]] = []
    for base in APP_DATA_DIRS:
        db = base / "conversation_summaries.db"
        if not db.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)) as con:
                rows = con.execute(
                    "SELECT conversation_id FROM conversation_summaries WHERE parent_conversation_id = ?",
                    (root_cid,),
                ).fetchall()
            for (child_cid,) in rows:
                tp = base / "brain" / child_cid / ".system_generated" / "logs" / "transcript.jsonl"
                if tp.exists():
                    out.append((tp, child_cid))
        except Exception:
            continue
    return out


def read_ultra_transcript_usage(
    transcript_path: str = "",
    conversation_id: str = "",
) -> dict[str, Any]:
    """Read exact Ultra token counts (this turn + cumulative session) from Antigravity's transcript.jsonl."""
    tp = resolve_transcript_path(transcript_path=transcript_path, conversation_id=conversation_id)
    if tp is None or not tp.exists():
        return {
            "found": False,
            "conversation_id": conversation_id,
            "turn_in": 0,
            "turn_cache": 0,
            "turn_out": 0,
            "turn_total": 0,
            "session_in": 0,
            "session_cache": 0,
            "session_out": 0,
            "session_total": 0,
            "turn_start_ts_utc": None,
            "turn_api_task_ids": [],
            "last_assistant_text": "",
        }

    resolved_cid = conversation_id or tp.parents[2].name
    entries: list[dict[str, Any]] = []
    try:
        with tp.open("r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    entries.append(json.loads(ln))
                except Exception:
                    continue
    except OSError:
        pass

    # Find index of latest USER_EXPLICIT USER_INPUT step, and when execution of this turn actually began
    # (using first PLANNER_RESPONSE after last_user_idx avoids attributing an earlier turn's API calls
    # when the user queued a follow-up message while the previous turn was still running).
    last_user_idx = -1
    turn_start_ts_utc: str | None = None
    turn_start_epoch: float | None = None
    for idx, o in enumerate(entries):
        if o.get("source") == "USER_EXPLICIT" and o.get("type") == "USER_INPUT":
            last_user_idx = idx
            turn_start_ts_utc = o.get("created_at")
            turn_start_epoch = _parse_iso_ts(turn_start_ts_utc)

    turn_exec_start_ts_utc: str | None = None
    for idx, o in enumerate(entries):
        if idx > last_user_idx and o.get("type") == "PLANNER_RESPONSE" and o.get("created_at"):
            turn_exec_start_ts_utc = o.get("created_at")
            break
    effective_turn_ts_utc = turn_exec_start_ts_utc or turn_start_ts_utc
    effective_turn_epoch = _parse_iso_ts(effective_turn_ts_utc) or turn_start_epoch

    sess_in = sess_ca = sess_out = 0
    turn_in = turn_ca = turn_out = 0
    last_assistant_text = ""
    turn_api_task_ids: list[str] = []
    seen_task_ids: set[str] = set()

    for idx, o in enumerate(entries):
        otype = o.get("type")
        if otype == "PLANNER_RESPONSE":
            it = int(o.get("input_tokens") or 0)
            ct = int(o.get("cache_read_tokens") or 0)
            ot = int(o.get("output_tokens") or 0)
            sess_in += it
            sess_ca += ct
            sess_out += ot
            if idx > last_user_idx:
                turn_in += it
                turn_ca += ct
                turn_out += ot
            content = str(o.get("content") or "").strip()
            if content:
                last_assistant_text = content
        elif idx > last_user_idx and otype == "GENERIC":
            raw_content = str(o.get("content") or "")
            if "task_id" in raw_content or "job_id" in raw_content:
                for m in _TASK_ID_IN_OUTPUT_RE.finditer(raw_content):
                    tid = m.group(1)
                    if tid not in seen_task_ids:
                        seen_task_ids.add(tid)
                        turn_api_task_ids.append(tid)

    # Roll in direct child subagents spawned by this conversation
    for child_tp, _ in _child_ids_for_root(resolved_cid):
        try:
            with child_tp.open("r", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    if not ln.strip():
                        continue
                    try:
                        o = json.loads(ln)
                    except Exception:
                        continue
                    if o.get("type") != "PLANNER_RESPONSE":
                        continue
                    it = int(o.get("input_tokens") or 0)
                    ct = int(o.get("cache_read_tokens") or 0)
                    ot = int(o.get("output_tokens") or 0)
                    sess_in += it
                    sess_ca += ct
                    sess_out += ot
                    ep = _parse_iso_ts(o.get("created_at"))
                    if effective_turn_epoch is not None and ep is not None and ep >= effective_turn_epoch - 2.0:
                        turn_in += it
                        turn_ca += ct
                        turn_out += ot
        except OSError:
            continue

    return {
        "found": True,
        "conversation_id": resolved_cid,
        "transcript_path": str(tp),
        "turn_in": turn_in,
        "turn_cache": turn_ca,
        "turn_out": turn_out,
        "turn_total": turn_in + turn_ca + turn_out,
        "session_in": sess_in,
        "session_cache": sess_ca,
        "session_out": sess_out,
        "session_total": sess_in + sess_ca + sess_out,
        "turn_start_ts_utc": effective_turn_ts_utc,
        "turn_api_task_ids": turn_api_task_ids,
        "last_assistant_text": last_assistant_text,
    }


def query_api_turn_usage(
    ledger: SpendLedger,
    *,
    since_ts_utc: str | None = None,
    task_id: str | None = None,
    conversation_id: str = "",
    turn_task_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Query exact Paid API spend and tokens for this turn (scoped by task_id or conversation_id + UTC window)."""
    day = local_today_str()
    dec = ledger.decide_tier(day)
    row = None
    tier_rows: list[Any] = []
    cid = (conversation_id or "").strip()
    clean_tids = [t.strip() for t in (turn_task_ids or []) if t and t.strip()]

    with ledger._connect() as con:
        if task_id:
            row = con.execute(
                """
                SELECT COUNT(*) AS turns,
                       MAX(model_id) AS model_id,
                       MAX(thinking_level) AS thinking_level,
                       GROUP_CONCAT(DISTINCT service_tier) AS tiers,
                       COALESCE(SUM(uncached_in_tokens), 0) AS unc_in,
                       COALESCE(SUM(cached_in_tokens), 0) AS cac_in,
                       COALESCE(SUM(output_tokens), 0) AS out_tok,
                       COALESCE(SUM(thoughts_tokens), 0) AS think_tok,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM api_calls
                WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()
            tier_rows = con.execute(
                "SELECT service_tier FROM api_calls WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        elif since_ts_utc:
            # Normalize ISO timestamp to UTC string comparable to ts_utc (+00:00).
            # Deliberately omit `day_local = ?` so cross-midnight PST turns never drop pre-midnight rows.
            ep = _parse_iso_ts(since_ts_utc)
            if ep is not None:
                since_norm = datetime.fromtimestamp(ep - 1.0, tz=timezone.utc).isoformat()
                if cid and clean_tids:
                    placeholders = ", ".join("?" for _ in clean_tids)
                    where_sql = f"(ts_utc >= ? AND conversation_id = ?) OR (ts_utc >= ? AND task_id IN ({placeholders}))"
                    params: tuple[Any, ...] = (since_norm, cid, since_norm, *clean_tids)
                elif cid:
                    where_sql = "ts_utc >= ? AND conversation_id = ?"
                    params = (since_norm, cid)
                else:
                    where_sql = "ts_utc >= ?"
                    params = (since_norm,)
                row = con.execute(
                    f"""
                    SELECT COUNT(*) AS turns,
                           MAX(model_id) AS model_id,
                           MAX(thinking_level) AS thinking_level,
                           GROUP_CONCAT(DISTINCT service_tier) AS tiers,
                           COALESCE(SUM(uncached_in_tokens), 0) AS unc_in,
                           COALESCE(SUM(cached_in_tokens), 0) AS cac_in,
                           COALESCE(SUM(output_tokens), 0) AS out_tok,
                           COALESCE(SUM(thoughts_tokens), 0) AS think_tok,
                           COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                    FROM api_calls
                    WHERE {where_sql}
                    """,
                    params,
                ).fetchone()
                tier_rows = con.execute(
                    f"SELECT service_tier FROM api_calls WHERE {where_sql} ORDER BY id ASC",
                    params,
                ).fetchall()

    turns = int(row["turns"] or 0) if row else 0
    unc_in = int(row["unc_in"] or 0) if row else 0
    cac_in = int(row["cac_in"] or 0) if row else 0
    out_tok = int(row["out_tok"] or 0) if row else 0
    think_tok = int(row["think_tok"] or 0) if row else 0
    cost_usd = float(row["cost_usd"] or 0.0) if row else 0.0
    model_id = (row["model_id"] or "") if row else ""
    thinking_level = (row["thinking_level"] or "") if row else ""
    tiers_raw = (row["tiers"] or "") if row else ""
    tiers_ordered = [str(r["service_tier"]).strip() for r in tier_rows if r["service_tier"]]

    return {
        "api_turns": turns,
        "model_id": model_id,
        "thinking_level": thinking_level,
        "tiers": tiers_raw,
        "tiers_ordered": tiers_ordered,
        "uncached_in": unc_in,
        "cached_in": cac_in,
        "output": out_tok,
        "thinking": think_tok,
        "total_tokens": unc_in + cac_in + out_tok + think_tok,
        "cost_usd": cost_usd,
        "daily_decision": dec,
    }


def _model_label(model_id: str, thinking_level: str) -> str:
    m = (model_id or "").lower()
    if "carbon" in m:
        return "Carbon High"
    if "neon" in m:
        return "Neon XHigh" if "xhigh" in (thinking_level or "").lower() else "Neon"
    return model_id or "API"


def build_unified_usage_footer(
    *,
    ultra: dict[str, Any],
    api_turns: int,
    api_cost_usd: float,
    api_uncached_in: int,
    api_cached_in: int,
    api_out: int,
    api_think: int,
    post_decision: ThrottleDecision,
    profile_label: str = "",
    tier_used: str = "standard",
    stopped_by_limit: bool = False,
    cumulative_api_cost_usd: float | None = None,
) -> str:
    """Format one compact, uniform footer showing BOTH Paid API ($ + tok + daily limit) and Ultra tokens."""
    pct_daily = round(post_decision.pct_used * 100.0, 1)
    flex_pct = int(round(post_decision.flex_threshold_pct * 100.0))

    if post_decision.tier == "ultra_fallback":
        daily_note = "100% LIMIT — Ultra fallback; reply `bump +$5`"
    elif post_decision.tier == "flex":
        daily_note = f"{pct_daily}% Flex -50%"
    else:
        daily_note = f"{pct_daily}%, Flex@{flex_pct}%"

    daily_str = f"Daily: ${post_decision.spent_today_usd:.2f}/${post_decision.effective_limit_usd:.2f} ({daily_note})"

    has_cum = cumulative_api_cost_usd is not None and cumulative_api_cost_usd > api_cost_usd + 1e-6
    cost_str = (
        f"${api_cost_usd:.3f} (${cumulative_api_cost_usd:.3f} total)"
        if has_cum
        else f"${api_cost_usd:.3f}"
    )

    api_tot = api_uncached_in + api_cached_in + api_out + api_think
    if api_turns > 0:
        tot_in = api_uncached_in + api_cached_in
        cache_pct = round(100.0 * api_cached_in / tot_in) if tot_in > 0 else 0
        if tier_used == "flex_to_standard":
            t_tag = "Flex->Std"
        elif tier_used == "standard_to_flex":
            t_tag = "Std->Flex"
        elif tier_used == "flex":
            t_tag = "Flex -50%"
        else:
            t_tag = "Std"
        prefix = f"API PAUSED ({profile_label} • {t_tag})" if stopped_by_limit else f"API ({profile_label} • {t_tag})"
        api_part = (
            f"{prefix}: {cost_str} "
            f"({fmt_tok(api_tot)} tok: {fmt_tok(api_think)} think, {fmt_tok(api_out)} out, {cache_pct}% cache)"
        )
    else:
        api_part = f"API: {cost_str} (0 tok)" if has_cum else "API: $0.000 (0 tok)"

    if ultra.get("found"):
        ultra_part = (
            f"Ultra: {fmt_tok(ultra['turn_total'])} tok turn ({fmt_tok(ultra['turn_out'])} out) "
            f"· {fmt_tok(ultra['session_total'])} sess"
        )
    else:
        ultra_part = "Ultra: n/a"

    return f"[Usage | {api_part} · {daily_str} | {ultra_part}]"


def compute_turn_stats(
    *,
    conversation_id: str = "",
    transcript_path: str = "",
    api_task_id: str = "",
    ledger: SpendLedger | None = None,
) -> dict[str, Any]:
    led = ledger or SpendLedger()
    ultra = read_ultra_transcript_usage(transcript_path=transcript_path, conversation_id=conversation_id)
    effective_cid = (conversation_id or "").strip()
    api = query_api_turn_usage(
        led,
        since_ts_utc=ultra.get("turn_start_ts_utc"),
        task_id=api_task_id or None,
        conversation_id=effective_cid,
        turn_task_ids=ultra.get("turn_api_task_ids") or None,
    )
    dec: ThrottleDecision = api["daily_decision"]
    tiers_ordered = api.get("tiers_ordered") or [t.strip() for t in (api["tiers"] or "").split(",") if t.strip()]
    tiers_set = set(tiers_ordered)
    if "standard" in tiers_set and "flex" in tiers_set:
        tier_used = "flex_to_standard" if tiers_ordered[-1] == "standard" else "standard_to_flex"
    elif "flex" in tiers_set:
        tier_used = "flex"
    else:
        tier_used = "standard"

    footer = build_unified_usage_footer(
        ultra=ultra,
        api_turns=api["api_turns"],
        api_cost_usd=api["cost_usd"],
        api_uncached_in=api["uncached_in"],
        api_cached_in=api["cached_in"],
        api_out=api["output"],
        api_think=api["thinking"],
        post_decision=dec,
        profile_label=_model_label(api["model_id"], api["thinking_level"]),
        tier_used=tier_used,
    )
    return {
        "footer": footer,
        "session_pin": led.get_session_pin(effective_cid) if effective_cid else None,
        "api": {
            "turns": api["api_turns"],
            "cost_usd": round(api["cost_usd"], 4),
            "tokens_total": api["total_tokens"],
            "tokens_thinking": api["thinking"],
            "tokens_output": api["output"],
            "tokens_uncached_in": api["uncached_in"],
            "tokens_cached_in": api["cached_in"],
            "daily_spend_usd": round(dec.spent_today_usd, 4),
            "daily_limit_usd": round(dec.effective_limit_usd, 2),
            "daily_pct_used": round(dec.pct_used * 100.0, 1),
            "active_tier": dec.tier,
        },
        "ultra": {
            "found": ultra["found"],
            "turn_total_tokens": ultra["turn_total"],
            "turn_output_tokens": ultra["turn_out"],
            "turn_input_tokens": ultra["turn_in"],
            "turn_cache_tokens": ultra["turn_cache"],
            "session_total_tokens": ultra["session_total"],
            "session_output_tokens": ultra["session_out"],
        },
    }
