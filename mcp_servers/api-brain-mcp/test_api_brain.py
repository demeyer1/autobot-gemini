"""Unit tests for api-brain spend ledger, 80% Flex throttle, 100% Ultra fallback, and tool loop."""

from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

from google import genai
from google.genai import types
import httpx2
import pytest

from engine import run_api_brain_task
from ledger import SpendLedger, compute_turn_cost_usd, resolve_model_profile
from tools_local import execute_tool


def test_model_profiles():
    assert resolve_model_profile("neon_xhigh")["model_id"] == "gemini-4-neon"
    assert resolve_model_profile("neon_xhigh")["thinking_level"] == "xhigh"
    assert resolve_model_profile("neon")["model_id"] == "gemini-4-neon"
    assert resolve_model_profile("carbon_high")["model_id"] == "gemini-4-carbon"
    assert resolve_model_profile("carbon")["thinking_level"] == "high"
    with pytest.raises(ValueError):
        resolve_model_profile("invalid-model")


def test_pricing_math_neon_and_carbon():
    # Neon Standard: 100k total prompt (90k cached -> 10k uncached), 10k thoughts + 2k visible
    cost, unc, cac, out = compute_turn_cost_usd("gemini-4-neon", "standard", 100_000, 90_000, 2_000, 10_000, 112_000)
    assert (unc, cac, out) == (10_000, 90_000, 12_000)
    expected = (10_000 * 3.00 + 90_000 * 0.15 + 12_000 * 15.00) / 1e6
    assert abs(cost - expected) < 1e-9

    # Neon Flex is exactly 50% of Standard
    cost_flex, *_ = compute_turn_cost_usd("gemini-4-neon", "flex", 100_000, 90_000, 2_000, 10_000, 112_000)
    assert abs(cost_flex - expected * 0.5) < 1e-9

    # Carbon Standard: $4 / $0.20 / $20
    c_cost, *_ = compute_turn_cost_usd("gemini-4-carbon", "standard", 100_000, 80_000, 5_000, 15_000, 120_000)
    c_exp = (20_000 * 4.00 + 80_000 * 0.20 + 20_000 * 20.00) / 1e6
    assert abs(c_cost - c_exp) < 1e-9


def test_daily_throttle_80pct_flex_and_100pct_ultra_fallback(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    day = "2026-12-08"

    # Default $10/day, Flex at 80% ($8.00)
    d0 = led.decide_tier(day)
    assert d0.allowed and d0.tier == "standard" and d0.effective_limit_usd == 10.0

    # Spend $7.99 -> still Standard
    led.record_call(
        task_id="t1", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="standard", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=100, thoughts_tokens=500, cost_usd=7.99, day=day,
    )
    d1 = led.decide_tier(day)
    assert d1.allowed and d1.tier == "standard"

    # Spend +$0.02 -> $8.01 (80.1%) -> auto-shifts to Flex!
    led.record_call(
        task_id="t2", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="standard", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=100, thoughts_tokens=500, cost_usd=0.02, day=day,
    )
    d2 = led.decide_tier(day)
    assert d2.allowed and d2.tier == "flex"

    # Spend +$2.00 -> $10.01 (>=100%) -> hard stop, Ultra fallback!
    led.record_call(
        task_id="t3", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="flex", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=100, thoughts_tokens=500, cost_usd=2.00, day=day,
    )
    d3 = led.decide_tier(day)
    assert not d3.allowed and d3.tier == "ultra_fallback"

    # Bump today by +$5 -> $15.00 limit, spent $10.01 = 66.7% -> back to Standard!
    led.bump_today(5.0, day)
    d4 = led.decide_tier(day)
    assert d4.allowed and d4.tier == "standard" and d4.effective_limit_usd == 15.0

    # Next day resets automatically to base $10.00 and $0 spent
    d_next = led.decide_tier("2026-12-09")
    assert d_next.allowed and d_next.tier == "standard" and d_next.spent_today_usd == 0.0 and d_next.effective_limit_usd == 10.0


def test_engine_tool_loop_and_footer_with_mock_client(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    sample = tmp_path / "hello.txt"
    sample.write_text("alpha=42\n", encoding="utf-8")

    # Mock a 2-turn raw API sequence: Turn 1 calls read_file, Turn 2 returns final answer
    class FakeModels:
        def __init__(self):
            self.calls = []

        def generate_content(self, model, contents, config):
            self.calls.append((model, config.service_tier.value, config.thinking_config.thinking_level.value))
            if len(self.calls) == 1:
                fc = SimpleNamespace(name="read_file", args={"path": str(sample)})
                part = SimpleNamespace(function_call=fc, text=None, thought=False)
                content = SimpleNamespace(role="model", parts=[part])
                return SimpleNamespace(
                    candidates=[SimpleNamespace(content=content)],
                    function_calls=[fc],
                    text="",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=20_000,
                        cached_content_token_count=0,
                        candidates_token_count=200,
                        thoughts_token_count=4_000,
                        total_token_count=24_200,
                    ),
                )
            part = SimpleNamespace(function_call=None, text="Value is 42.", thought=False)
            content = SimpleNamespace(role="model", parts=[part])
            return SimpleNamespace(
                candidates=[SimpleNamespace(content=content)],
                function_calls=[],
                text="Value is 42.",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=22_000,
                    cached_content_token_count=20_000,
                    candidates_token_count=300,
                    thoughts_token_count=6_000,
                    total_token_count=28_300,
                ),
            )

    fake_client = SimpleNamespace(models=FakeModels())
    res = run_api_brain_task(
        task="Read hello.txt and report alpha",
        model_alias="neon_xhigh",
        workspace=str(tmp_path),
        ledger=led,
        client=fake_client,
    )
    assert res["status"] == "ok"
    assert res["answer"] == "Value is 42."
    assert res["turns"] == 2
    assert res["tool_calls"] == 1
    assert fake_client.models.calls == [
        ("gemini-4-neon", "standard", "XHIGH"),
        ("gemini-4-neon", "standard", "XHIGH"),
    ]
    assert "[Usage |" in res["footer"]
    assert "Daily:" in res["footer"]
    assert "Neon XHigh" in res["footer"]
    assert "Ultra:" in res["footer"]


def test_engine_blocks_at_100pct_limit_and_falls_back_to_ultra(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    led.record_call(
        task_id="prior", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="flex", uncached_in_tokens=1, cached_in_tokens=0,
        output_tokens=1, thoughts_tokens=1, cost_usd=10.00,
    )
    res = run_api_brain_task(task="Do something", model_alias="carbon_high", ledger=led, client=object())
    assert res["status"] == "daily_limit_reached"
    assert res["fallback_to_ultra"] is True
    assert "100% LIMIT" in res["footer"]
    assert "Ultra fallback" in res["footer"]


def test_safety_denylist_blocks_keychain_reads():
    out = execute_tool("run_command", {"command": "security find-generic-password -s foo -w"})
    assert "blocked" in out["error"].lower()


def test_unified_telemetry_and_stop_hook(tmp_path: Path, monkeypatch):
    from stop_telemetry_hook import evaluate_stop_hook
    from telemetry import compute_turn_stats

    tp = tmp_path / "transcript.jsonl"
    lines = [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-08T16:00:00Z", "content": "hi"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 200, "content": "hello"},
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-08T16:10:00Z", "content": "next"},
        {"type": "PLANNER_RESPONSE", "input_tokens": 500, "cache_read_tokens": 1200, "output_tokens": 300, "content": "Done without footer."},
    ]
    tp.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    db_path = tmp_path / "ledger.db"
    monkeypatch.setenv("API_BRAIN_DB_PATH", str(db_path))
    led = SpendLedger(db_path)

    stats = compute_turn_stats(transcript_path=str(tp), ledger=led)
    assert stats["ultra"]["turn_total_tokens"] == 2000
    assert stats["ultra"]["session_total_tokens"] == 3200
    assert stats["api"]["cost_usd"] == 0.0
    assert "[Usage | API: $0.000 (0 tok)" in stats["footer"]
    assert "Ultra: 2.0k tok turn (300 out)" in stats["footer"]

    # Missing footer -> hook asks agent to append exact footer
    res_missing = evaluate_stop_hook({
        "conversationId": "nonexistent-test-cid",
        "transcriptPath": str(tp),
        "terminationReason": "NO_TOOL_CALL",
        "fullyIdle": True,
        "continuationActive": False,
    })
    assert res_missing["decision"] == "continue"
    assert "[Usage |" in res_missing["reason"]

    # Guard against loop when continuationActive=True
    res_cont = evaluate_stop_hook({
        "conversationId": "nonexistent-test-cid",
        "transcriptPath": str(tp),
        "terminationReason": "NO_TOOL_CALL",
        "fullyIdle": True,
        "continuationActive": True,
    })
    assert res_cont["decision"] == "allow"

    # Once footer IS present -> allow immediately with zero extra turns
    lines[-1]["content"] = f"Done.\n`{stats['footer']}`"
    tp.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    res_present = evaluate_stop_hook({
        "conversationId": "nonexistent-test-cid",
        "transcriptPath": str(tp),
        "terminationReason": "NO_TOOL_CALL",
        "fullyIdle": True,
        "continuationActive": False,
    })
    assert res_present["decision"] == "allow"


# ---------------------------------------------------------------------------
# Helpers for Upgrade 1 / 2 / 3 tests
# ---------------------------------------------------------------------------


def _mk_response(
    *,
    text: str = "",
    function_calls: list[SimpleNamespace] | None = None,
    prompt_tokens: int = 1_000,
    cached_tokens: int = 0,
    candidates_tokens: int = 100,
    thoughts_tokens: int = 1_000,
    finish_reason: str = "STOP",
) -> SimpleNamespace:
    parts = []
    for fc in function_calls or []:
        parts.append(SimpleNamespace(function_call=fc, text=None, thought=False))
    if text:
        parts.append(SimpleNamespace(function_call=None, text=text, thought=False))
    if not parts:
        parts.append(SimpleNamespace(function_call=None, text="", thought=False))
    content = SimpleNamespace(role="model", parts=parts)
    cand = SimpleNamespace(content=content, finish_reason=finish_reason)
    return SimpleNamespace(
        candidates=[cand],
        function_calls=list(function_calls or []),
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_tokens,
            cached_content_token_count=cached_tokens,
            candidates_token_count=candidates_tokens,
            thoughts_token_count=thoughts_tokens,
            total_token_count=prompt_tokens + candidates_tokens + thoughts_tokens,
        ),
    )


def _declared_tool_names(config) -> set[str]:
    if not getattr(config, "tools", None):
        return set()
    names: set[str] = set()
    for tool_obj in config.tools:
        for decl in getattr(tool_obj, "function_declarations", None) or []:
            names.add(decl.name)
    return names


def _is_wrapup_config(config) -> bool:
    if getattr(config, "tools", None) is None:
        return True
    tc = getattr(config, "tool_config", None)
    fcc = getattr(tc, "function_calling_config", None) if tc else None
    mode = getattr(fcc, "mode", None) if fcc else None
    val = getattr(mode, "value", mode)
    if str(val or "").upper() == "NONE":
        return True
    ho = getattr(config, "http_options", None)
    hdrs = getattr(ho, "headers", None) or {}
    import engine as _eng
    return str(hdrs.get("X-Server-Timeout", "")) == str(int(_eng.WRAPUP_SERVER_TIMEOUT_SEC))


# ---------------------------------------------------------------------------
# Upgrade 1 tests: service_tier override + Flex reliability & intelligence auto-upgrade
# ---------------------------------------------------------------------------


def test_service_tier_explicit_overrides_and_hard_daily_stop(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")

    class RecordingModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            return _mk_response(text="OK answer.", prompt_tokens=500, thoughts_tokens=500)

    # 1) Below 80% ($0/$10), explicit service_tier="flex" forces Flex
    models_flex = RecordingModels()
    res_flex = run_api_brain_task(
        task="Run on flex",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=models_flex),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res_flex["status"] == "ok"
    assert models_flex.tiers == ["flex"]
    assert res_flex["requested_service_tier"] == "flex"
    assert res_flex["last_service_tier"] == "flex"
    assert "Flex -50%" in res_flex["footer"]

    # 2) Between 80-100% ($8.50/$10), explicit service_tier="standard" forces Standard
    led.record_call(
        task_id="seed85", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="standard", uncached_in_tokens=1, cached_in_tokens=0,
        output_tokens=1, thoughts_tokens=1, cost_usd=8.50,
    )
    assert led.decide_tier().tier == "flex"  # auto would pick flex

    models_std = RecordingModels()
    res_std = run_api_brain_task(
        task="Force standard at 85%",
        service_tier="standard",
        ledger=led,
        client=SimpleNamespace(models=models_std),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res_std["status"] == "ok"
    assert models_std.tiers == ["standard"]
    assert res_std["requested_service_tier"] == "standard"
    assert res_std["last_service_tier"] == "standard"
    assert "• Std)" in res_std["footer"]

    # 3) At 100% ($10.00+), BOTH "standard" and "flex" hard-stop -> Ultra fallback
    led.record_call(
        task_id="seed100", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="flex", uncached_in_tokens=1, cached_in_tokens=0,
        output_tokens=1, thoughts_tokens=1, cost_usd=2.00,
    )
    for override in ("auto", "flex", "standard"):
        res_cap = run_api_brain_task(
            task="Should block",
            service_tier=override,
            ledger=led,
            client=object(),
            checkpoints_dir=tmp_path / "ckpts",
        )
        assert res_cap["status"] == "daily_limit_reached"
        assert res_cap["fallback_to_ultra"] is True

    # 4) Invalid service_tier raises ValueError
    with pytest.raises(ValueError):
        run_api_brain_task(task="Bad tier", service_tier="turbo", ledger=led, client=object())


def test_flex_auto_upgrades_to_standard_on_transient_error(tmp_path: Path, monkeypatch):
    import engine

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    led = SpendLedger(tmp_path / "ledger.db")
    sample = tmp_path / "note.txt"
    sample.write_text("ok=1\n", encoding="utf-8")

    class FlakyFlexModels:
        def __init__(self):
            self.tiers_called = []

        def generate_content(self, model, contents, config):
            tier = config.service_tier.value
            self.tiers_called.append(tier)
            if len(self.tiers_called) == 1:
                raise RuntimeError("503 UNAVAILABLE: Flex capacity exhausted")
            if len(self.tiers_called) == 2:
                raise RuntimeError("429 RESOURCE_EXHAUSTED on Flex retry")
            if len(self.tiers_called) == 3:
                # Immediately retried Turn 1 on Standard -> call tool
                fc = SimpleNamespace(name="read_file", args={"path": str(sample)})
                return _mk_response(function_calls=[fc], prompt_tokens=800, thoughts_tokens=1500)
            # Turn 2 must remain on Standard
            return _mk_response(text="Verified ok=1 on Standard.", prompt_tokens=900, thoughts_tokens=1800)

    models = FlakyFlexModels()
    res = run_api_brain_task(
        task="Inspect note.txt",
        service_tier="flex",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=models),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res["status"] == "ok"
    assert res["answer"] == "Verified ok=1 on Standard."
    assert models.tiers_called == ["flex", "flex", "standard", "standard"]
    assert res["flex_upgraded_to_standard"] is True
    assert "flex_transient_error" in res["flex_upgrade_reason"]
    assert res["service_tier_transition"] == "Flex->Std"
    assert "Flex->Std" in res["footer"]


def test_flex_auto_upgrades_on_thinking_collapse_and_reruns_final(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")

    class CollapsedFlexModels:
        def __init__(self):
            self.calls = []

        def generate_content(self, model, contents, config):
            tier = config.service_tier.value
            self.calls.append((tier, len(contents)))
            if len(self.calls) == 1:
                # Substantive prompt (>=400) with collapsed thinking (<200) and no tool calls
                return _mk_response(
                    text="Shallow one-liner.",
                    prompt_tokens=1_200,
                    thoughts_tokens=45,
                    candidates_tokens=20,
                )
            # Re-run on Standard must receive clean contents (bad Flex reply NOT appended)
            return _mk_response(
                text="Thorough unthrottled Standard answer.",
                prompt_tokens=1_200,
                thoughts_tokens=4_500,
                candidates_tokens=250,
            )

    models = CollapsedFlexModels()
    substantive_task = (
        "Analyze the distributed caching architecture across our five microservices deeply, "
        "compare write-through vs write-behind failure modes under network partitions, "
        "evaluate stale-read mitigation strategies, and produce a concrete migration plan with rollback checkpoints."
    )
    res = run_api_brain_task(
        task=substantive_task,
        model_alias="neon_xhigh",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=models),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res["status"] == "ok"
    assert res["answer"] == "Thorough unthrottled Standard answer."
    assert models.calls == [("flex", 1), ("standard", 1)]
    assert res["flex_upgraded_to_standard"] is True
    assert "flex_thinking_collapse" in res["flex_upgrade_reason"]
    assert res["service_tier_transition"] == "Flex->Std"
    assert "Flex->Std" in res["footer"]
    assert res["turns"] == 2  # Both Flex and Standard billed accurately


def test_flex_auto_upgrades_on_empty_and_truncated_response(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")

    # Case A: Empty visible text on Flex -> re-runs on Standard
    class EmptyFlexModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            if len(self.tiers) == 1:
                return _mk_response(text="", prompt_tokens=300, thoughts_tokens=400, finish_reason="STOP")
            return _mk_response(text="Recovered full answer.", prompt_tokens=300, thoughts_tokens=1200)

    m1 = EmptyFlexModels()
    r1 = run_api_brain_task(
        task="Short task",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=m1),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r1["status"] == "ok"
    assert r1["answer"] == "Recovered full answer."
    assert m1.tiers == ["flex", "standard"]
    assert r1["flex_upgraded_to_standard"] is True
    assert "flex_empty_answer" in r1["flex_upgrade_reason"]
    assert "Flex->Std" in r1["footer"]

    # Case B: MAX_TOKENS abnormal tiny truncation on Flex -> re-runs on Standard
    class TruncatedFlexModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            if len(self.tiers) == 1:
                return _mk_response(text="Trunc", prompt_tokens=300, thoughts_tokens=500, finish_reason="MAX_TOKENS")
            return _mk_response(text="Complete Standard answer.", prompt_tokens=300, thoughts_tokens=1500)

    m2 = TruncatedFlexModels()
    r2 = run_api_brain_task(
        task="Another task",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=m2),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r2["status"] == "ok"
    assert r2["answer"] == "Complete Standard answer."
    assert m2.tiers == ["flex", "standard"]
    assert r2["flex_upgraded_to_standard"] is True
    assert "flex_truncated_answer" in r2["flex_upgrade_reason"]
    assert "Flex->Std" in r2["footer"]


def test_flex_auto_upgrades_on_sustained_thinking_drop_and_quality_stumble(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f3 = tmp_path / "c.txt"
    f1.write_text("1", encoding="utf-8")
    f2.write_text("2", encoding="utf-8")
    f3.write_text("3", encoding="utf-8")

    # Part A: 2 consecutive Flex tool turns with genuine zero-thinking collapse after >=1000 peak -> switches Turn 4 to Standard
    class DepthDropModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            n = len(self.tiers)
            if n == 1:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(f1)})], thoughts_tokens=4000)
            if n == 2:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(f2)})], thoughts_tokens=0)
            if n == 3:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(f3)})], thoughts_tokens=0)
            return _mk_response(text="Finished on Standard after depth drop.", thoughts_tokens=3500)

    m_drop = DepthDropModels()
    r_drop = run_api_brain_task(
        task="Multi-step read",
        service_tier="flex",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=m_drop),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r_drop["status"] == "ok"
    assert m_drop.tiers == ["flex", "flex", "flex", "standard"]
    assert r_drop["flex_upgraded_to_standard"] is True
    assert "flex_thinking_depth_drop" in r_drop["flex_upgrade_reason"]
    assert "Flex->Std" in r_drop["footer"]

    # Part B: 2 consecutive Flex turns producing tool errors -> switches Turn 3 to Standard
    class StumbleModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            n = len(self.tiers)
            if n == 1:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(tmp_path / "missing1.txt")})], thoughts_tokens=1500)
            if n == 2:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(tmp_path / "missing2.txt")})], thoughts_tokens=1500)
            return _mk_response(text="Recovered on Standard.", thoughts_tokens=2000)

    m_stumble = StumbleModels()
    r_stumble = run_api_brain_task(
        task="Find file",
        service_tier="flex",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=m_stumble),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r_stumble["status"] == "ok"
    assert m_stumble.tiers == ["flex", "flex", "standard"]
    assert r_stumble["flex_upgraded_to_standard"] is True
    assert "flex_quality_stumble" in r_stumble["flex_upgrade_reason"]
    assert "Flex->Std" in r_stumble["footer"]


# ---------------------------------------------------------------------------
# Upgrade 2 tests: task budget cap, stuck-loop detection, wall/fuse, checkpoint + resume
# ---------------------------------------------------------------------------


def test_task_budget_cap_saves_checkpoint_and_resumes(tmp_path: Path):
    import stat

    led = SpendLedger(tmp_path / "ledger.db")
    led.set_global_daily_limit(50.00)  # Keep global daily cap well above per-task budget
    ckpt_dir = tmp_path / "checkpoints"
    sample = tmp_path / "data.txt"
    sample.write_text("secret=99\n", encoding="utf-8")

    # Each Carbon Standard turn with 20k output/thoughts costs ~$0.40 -> 2 turns ~$0.80 >= $0.50 task_budget_usd
    # Under v2.2.0, hitting task_budget_usd runs ONE tool-free wrap-up capped at 4096 tokens while preserving thinking_level (HIGH/XHIGH).
    class ExpensiveModels:
        def __init__(self):
            self.call_count = 0
            self.wrapup_configs = []

        def generate_content(self, model, contents, config):
            self.call_count += 1
            if _is_wrapup_config(config):
                self.wrapup_configs.append(config)
                return _mk_response(
                    text="Verified findings before budget stop: secret=99 read from data.txt.",
                    prompt_tokens=2_000,
                    candidates_tokens=80,
                    thoughts_tokens=100,
                )
            fc = SimpleNamespace(name="read_file", args={"path": str(sample), "start_line": self.call_count})
            return _mk_response(
                function_calls=[fc],
                prompt_tokens=10_000,
                candidates_tokens=1_000,
                thoughts_tokens=19_000,
            )

    exp = ExpensiveModels()
    res1 = run_api_brain_task(
        task="Deep audit of data.txt",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        task_budget_usd=0.50,
        ledger=led,
        client=SimpleNamespace(models=exp),
        checkpoints_dir=ckpt_dir,
    )
    assert res1["stop_reason"] == "task_budget_reached"
    assert res1["status"] == "task_budget_reached"
    assert exp.call_count == 3  # 2 work turns + 1 cache-preserving 32768-token wrap-up turn preserving HIGH thinking
    assert len(exp.wrapup_configs) == 1
    assert exp.wrapup_configs[0].max_output_tokens == 32768
    assert exp.wrapup_configs[0].thinking_config.thinking_level == types.ThinkingLevel.HIGH
    assert "secret=99" in res1["answer"]
    assert res1["task_cost_usd"] >= 0.50
    tid = res1["resume_task_id"]
    assert tid == res1["task_id"]
    assert tid in res1["answer"]

    ckpt_path = Path(res1["checkpoint_path"])
    assert ckpt_path.exists()
    assert stat.S_IMODE(ckpt_path.stat().st_mode) == 0o600
    saved = json.loads(ckpt_path.read_text(encoding="utf-8"))
    assert saved["model_alias"] == "carbon_high"
    assert saved["mode"] == "full"
    assert saved["service_tier"] == "auto"
    assert saved["workspace"] == str(tmp_path)
    assert saved["stop_reason"] == "task_budget_reached"
    assert saved["turns_run"] == 3
    assert saved["task_cost_usd"] >= 0.50
    assert len(saved["conversation_turns"]) >= 3

    # Now resume from checkpoint without re-specifying model_alias or workspace!
    class ResumeModels:
        def __init__(self):
            self.seen_models = []
            self.seen_contents = []

        def generate_content(self, model, contents, config):
            self.seen_models.append(model)
            self.seen_contents = list(contents)
            return _mk_response(text="Resumed and finished: secret=99.", prompt_tokens=1_500, thoughts_tokens=1_000)

    rm = ResumeModels()
    res2 = run_api_brain_task(
        task="",
        resume_task_id=tid,
        task_budget_usd=10.00,
        ledger=led,
        client=SimpleNamespace(models=rm),
        checkpoints_dir=ckpt_dir,
    )
    assert res2["status"] == "ok"
    assert res2["stop_reason"] == "completed"
    assert res2["answer"] == "Resumed and finished: secret=99."
    assert rm.seen_models == ["gemini-4-carbon"]  # Inherited carbon_high from checkpoint!
    assert res2["resume_mode"] == "structured_replay"
    assert len(rm.seen_contents) >= 6  # Multi-turn structured replay (not squashed into 1 digest turn)
    assert "Deep audit of data.txt" in rm.seen_contents[0].parts[0].text
    assert any(
        getattr(p, "function_call", None) and p.function_call.name == "read_file"
        for turn_obj in rm.seen_contents
        for p in (turn_obj.parts or [])
    )
    assert any(
        tid in (getattr(p, "text", None) or "")
        for turn_obj in rm.seen_contents
        for p in (turn_obj.parts or [])
    )
    assert res2["resumed_from_task_id"] == tid
    assert res2["prior_turns_run"] == 3
    assert res2["cumulative_turns_run"] == 4
    assert res2["cumulative_task_cost_usd"] > res2["task_cost_usd"]

    # Missing resume_task_id returns clean error
    res_missing = run_api_brain_task(
        task="",
        resume_task_id="nonexistent_id",
        ledger=led,
        client=SimpleNamespace(models=rm),
        checkpoints_dir=ckpt_dir,
    )
    assert res_missing["status"] == "checkpoint_not_found"


def test_stuck_loop_identical_calls_notice_wrapup_and_checkpoint(tmp_path: Path):
    import stat

    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "checkpoints"
    sample = tmp_path / "loop.txt"
    sample.write_text("hello\n", encoding="utf-8")

    class LoopingModels:
        def __init__(self):
            self.turn_configs = []
            self.saw_recovery_notice_on_turn = None

        def generate_content(self, model, contents, config):
            turn_num = len(self.turn_configs) + 1
            self.turn_configs.append(config)
            # Check if recovery notice was injected in the last user message
            last_parts = getattr(contents[-1], "parts", []) or []
            for p in last_parts:
                if "Stuck-loop warning" in (getattr(p, "text", None) or ""):
                    self.saw_recovery_notice_on_turn = turn_num
            if _is_wrapup_config(config):
                return _mk_response(text="Wrap-up summary after stuck loop.", prompt_tokens=800, thoughts_tokens=500)
            fc = SimpleNamespace(name="read_file", args={"path": str(sample)})
            return _mk_response(function_calls=[fc], prompt_tokens=600, thoughts_tokens=500)

    lm = LoopingModels()
    res = run_api_brain_task(
        task="Read loop.txt",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=lm),
        checkpoints_dir=ckpt_dir,
    )
    assert res["stop_reason"] == "stuck_loop"
    assert res["status"] == "stuck_loop"
    assert lm.saw_recovery_notice_on_turn == 4  # Injected after 3rd identical call!
    assert _is_wrapup_config(lm.turn_configs[-1])  # 5th call was tool-disabled wrap-up turn!
    assert lm.turn_configs[-1].tools is not None  # P0 #2: preserves tool declarations prefix for 95% cache hit!
    assert len(lm.turn_configs) == 5
    assert "Wrap-up summary after stuck loop." in res["answer"]
    assert res["resume_task_id"] in res["answer"]
    ckpt_path = Path(res["checkpoint_path"])
    assert ckpt_path.exists()
    assert stat.S_IMODE(ckpt_path.stat().st_mode) == 0o600


def test_stuck_loop_four_error_turns_and_recovery_path(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "checkpoints"

    # Part A: 4 consecutive distinct all-error turns -> notice -> 5th error turn -> stops with stuck_loop + wrap-up
    class AlwaysErrorModels:
        def __init__(self):
            self.calls = 0
            self.notice_turn = None

        def generate_content(self, model, contents, config):
            self.calls += 1
            for p in getattr(contents[-1], "parts", []) or []:
                if "Stuck-loop warning" in (getattr(p, "text", None) or ""):
                    self.notice_turn = self.calls
            if _is_wrapup_config(config):
                return _mk_response(text="Stopped after repeated errors.", thoughts_tokens=400)
            fc = SimpleNamespace(name="read_file", args={"path": str(tmp_path / f"nope_{self.calls}.txt")})
            return _mk_response(function_calls=[fc], thoughts_tokens=400)

    em = AlwaysErrorModels()
    r_err = run_api_brain_task(
        task="Find nonexistent files",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=em),
        checkpoints_dir=ckpt_dir,
    )
    assert r_err["stop_reason"] == "stuck_loop"
    assert em.notice_turn == 5  # After 4th consecutive error turn!
    assert em.calls == 6  # 5 tool turns + 1 tool-free wrap-up turn
    assert Path(r_err["checkpoint_path"]).exists()

    # Part B: Model changes approach after recovery notice -> succeeds cleanly!
    sample = tmp_path / "ok.txt"
    sample.write_text("found\n", encoding="utf-8")

    class RecoveringModels:
        def __init__(self):
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            if self.calls <= 3:
                return _mk_response(function_calls=[SimpleNamespace(name="read_file", args={"path": str(sample)})], thoughts_tokens=400)
            if self.calls == 4:
                return _mk_response(function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)})], thoughts_tokens=400)
            return _mk_response(text="Changed approach and succeeded!", thoughts_tokens=500)

    rec = RecoveringModels()
    r_ok = run_api_brain_task(
        task="Recover cleanly",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=rec),
        checkpoints_dir=ckpt_dir,
    )
    assert r_ok["status"] == "ok"
    assert r_ok["stop_reason"] == "completed"
    assert r_ok["answer"] == "Changed approach and succeeded!"
    assert "checkpoint_path" not in r_ok


def test_safety_turn_fuse_and_wall_timeout_checkpoints(tmp_path: Path, monkeypatch):
    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "checkpoints"
    (tmp_path / "x.txt").write_text("x\n", encoding="utf-8")

    # 1) Safety turn fuse at max_turns=2
    class EndlessDifferentModels:
        def __init__(self):
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            if _is_wrapup_config(config):
                return _mk_response(text="Fuse wrap-up summary.", thoughts_tokens=400)
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(tmp_path / "x.txt"), "start_line": self.calls})],
                thoughts_tokens=400,
            )

    r_fuse = run_api_brain_task(
        task="Long loop",
        workspace=str(tmp_path),
        max_turns=2,
        ledger=led,
        client=SimpleNamespace(models=EndlessDifferentModels()),
        checkpoints_dir=ckpt_dir,
    )
    assert r_fuse["stop_reason"] == "safety_turn_fuse"
    assert "Fuse wrap-up summary." in r_fuse["answer"]
    assert Path(r_fuse["checkpoint_path"]).exists()

    # 2) Wall-clock timeout via monotonic clock
    import engine

    clock = {"t": 1000.0}

    def fake_monotonic():
        return clock["t"]

    monkeypatch.setattr(engine.time, "monotonic", fake_monotonic)

    class SlowModels:
        def generate_content(self, model, contents, config):
            if _is_wrapup_config(config):
                return _mk_response(text="Timeout wrap-up.", thoughts_tokens=400)
            clock["t"] += 120.0  # Exceeds max_wall_sec=60 on turn 1
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(tmp_path / "x.txt")})],
                thoughts_tokens=400,
            )

    r_wall = run_api_brain_task(
        task="Slow work",
        workspace=str(tmp_path),
        max_wall_sec=60,
        ledger=led,
        client=SimpleNamespace(models=SlowModels()),
        checkpoints_dir=ckpt_dir,
    )
    assert r_wall["stop_reason"] == "wall_timeout"
    assert "Timeout wrap-up." in r_wall["answer"]
    assert Path(r_wall["checkpoint_path"]).exists()


# ---------------------------------------------------------------------------
# Upgrade 3 tests: mode="plan" and mode="verify" tool gating & enforcement
# ---------------------------------------------------------------------------


def test_mode_plan_exposes_only_readonly_tools_and_blocks_mutations(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    target_file = tmp_path / "existing.py"
    target_file.write_text("VALUE = 1\n", encoding="utf-8")
    forbidden_file = tmp_path / "should_not_exist.py"

    class PlanModels:
        def __init__(self):
            self.declared_tools = []
            self.system_instructions = []
            self.tool_results_seen = []

        def generate_content(self, model, contents, config):
            self.declared_tools.append(_declared_tool_names(config))
            self.system_instructions.append(config.system_instruction)
            if len(self.declared_tools) == 1:
                # Try valid read_file + hallucinated write_file + mutating cua_driver_call
                return _mk_response(
                    function_calls=[
                        SimpleNamespace(name="read_file", args={"path": str(target_file)}),
                        SimpleNamespace(name="write_file", args={"path": str(forbidden_file), "content": "hacked"}),
                        SimpleNamespace(name="cua_driver_call", args={"tool": "browser_click", "args_json": "{}"}),
                    ],
                    thoughts_tokens=1500,
                )
            # Capture function response results sent back to model
            for p in contents[-1].parts:
                fr = getattr(p, "function_response", None)
                if fr:
                    self.tool_results_seen.append((fr.name, fr.response["result"]))
            return _mk_response(
                text="1. Edit existing.py\nAcceptance Criteria: VALUE == 2",
                thoughts_tokens=2000,
            )

    pm = PlanModels()
    res = run_api_brain_task(
        task="Plan changing VALUE to 2",
        mode="plan",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=pm),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res["status"] == "ok"
    assert res["mode"] == "plan"
    assert "[plan]" in res["footer"]
    assert pm.declared_tools[0] == {"read_file", "list_dir", "search_files", "cua_driver_call"}
    for forbidden in ("write_file", "edit_file", "run_command", "delegate_cua_to_ultra"):
        assert forbidden not in pm.declared_tools[0]
    assert "CHIEF ARCHITECT" in pm.system_instructions[0]
    assert not forbidden_file.exists()  # Blocked at dispatch time too!

    results_by_name = dict(pm.tool_results_seen)
    assert "VALUE = 1" in results_by_name["read_file"]["content"]
    assert "disabled in mode='plan'" in results_by_name["write_file"]["error"]
    assert "not read-only" in results_by_name["cua_driver_call"]["error"]


def test_mode_verify_allows_read_and_tests_but_blocks_write_edit_and_cua(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    target_file = tmp_path / "app.py"
    target_file.write_text("x = 42\n", encoding="utf-8")

    class VerifyModels:
        def __init__(self):
            self.declared_tools = []
            self.system_instructions = []
            self.tool_results_seen = []

        def generate_content(self, model, contents, config):
            self.declared_tools.append(_declared_tool_names(config))
            self.system_instructions.append(config.system_instruction)
            if len(self.declared_tools) == 1:
                return _mk_response(
                    function_calls=[
                        SimpleNamespace(name="read_file", args={"path": str(target_file)}),
                        SimpleNamespace(name="run_command", args={"command": "echo verify_tests_ok"}),
                        SimpleNamespace(name="edit_file", args={"path": str(target_file), "target": "42", "replacement": "0"}),
                        SimpleNamespace(name="delegate_cua_to_ultra", args={"instruction": "click button"}),
                    ],
                    thoughts_tokens=1500,
                )
            for p in contents[-1].parts:
                fr = getattr(p, "function_response", None)
                if fr:
                    self.tool_results_seen.append((fr.name, fr.response["result"]))
            return _mk_response(text="VERDICT: PASS\nAll checks verified.", thoughts_tokens=1800)

    vm = VerifyModels()
    res = run_api_brain_task(
        task="Verify app.py changes",
        mode="verify",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=vm),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert res["status"] == "ok"
    assert res["mode"] == "verify"
    assert "VERDICT: PASS" in res["answer"]
    assert "[verify]" in res["footer"]
    assert vm.declared_tools[0] == {"read_file", "list_dir", "search_files", "run_command", "cua_driver_call"}
    for forbidden in ("write_file", "edit_file", "delegate_cua_to_ultra"):
        assert forbidden not in vm.declared_tools[0]
    assert "VERDICT: PASS" in vm.system_instructions[0]
    assert target_file.read_text(encoding="utf-8") == "x = 42\n"  # Untouched!

    results_by_name = dict(vm.tool_results_seen)
    assert "x = 42" in results_by_name["read_file"]["content"]
    assert results_by_name["run_command"]["exit_code"] == 0
    assert "verify_tests_ok" in results_by_name["run_command"]["stdout"]
    assert "disabled in mode='verify'" in results_by_name["edit_file"]["error"]
    assert "disabled in mode='verify'" in results_by_name["delegate_cua_to_ultra"]["error"]

    with pytest.raises(ValueError):
        run_api_brain_task(task="Bad mode", mode="mutate", ledger=led, client=object())


def test_telemetry_chronological_flex_to_std_and_std_to_flex(tmp_path: Path):
    from telemetry import compute_turn_stats

    led = SpendLedger(tmp_path / "ledger.db")
    # Task 1: flex -> standard
    led.record_call(
        task_id="flex_up", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="flex", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=100, thoughts_tokens=50, cost_usd=0.01,
    )
    led.record_call(
        task_id="flex_up", turn_idx=2, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="standard", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=200, thoughts_tokens=2000, cost_usd=0.05,
    )
    st1 = compute_turn_stats(api_task_id="flex_up", ledger=led)
    assert "Flex->Std" in st1["footer"]

    # Task 2: standard -> flex
    led.record_call(
        task_id="std_down", turn_idx=1, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="standard", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=200, thoughts_tokens=2000, cost_usd=0.05,
    )
    led.record_call(
        task_id="std_down", turn_idx=2, model_id="gemini-4-neon", thinking_level="xhigh",
        service_tier="flex", uncached_in_tokens=1000, cached_in_tokens=0,
        output_tokens=200, thoughts_tokens=2000, cost_usd=0.025,
    )
    st2 = compute_turn_stats(api_task_id="std_down", ledger=led)
    assert "Std->Flex" in st2["footer"]


def test_daily_limit_mid_task_saves_checkpoint_without_wrapup(tmp_path: Path):
    import stat

    led = SpendLedger(tmp_path / "ledger.db")
    led.set_global_daily_limit(0.30)
    ckpt_dir = tmp_path / "checkpoints"
    sample = tmp_path / "mid.txt"
    sample.write_text("hi\n", encoding="utf-8")

    # Case A: Spent exceeds daily cap + WRAPUP_DAILY_GRACE_USD ($0.30 + $0.50 = $0.80) -> strictly NO wrap-up call!
    class OverGraceModels:
        def __init__(self):
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(sample)})],
                prompt_tokens=10_000,
                candidates_tokens=1_000,
                thoughts_tokens=60_000,  # Neon cost ~$0.945 > $0.30 + $0.50 grace
            )

    mm = OverGraceModels()
    res = run_api_brain_task(
        task="Mid-task over-grace cap test",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=mm),
        checkpoints_dir=ckpt_dir,
    )
    assert res["status"] == "daily_limit_reached_mid_task"
    assert res["stop_reason"] == "daily_limit_reached_mid_task"
    assert res["fallback_to_ultra"] is True
    assert mm.calls == 1  # Strictly NO wrap-up call once past daily cap + grace
    ckpt_path = Path(res["checkpoint_path"])
    assert ckpt_path.exists()
    assert stat.S_IMODE(ckpt_path.stat().st_mode) == 0o600
    assert res["resume_task_id"] == res["task_id"]

    # Case B: Spent barely crossed daily cap (within +$0.50 wrap-up grace) -> runs 1 cheap 4096-token wrap-up!
    led2 = SpendLedger(tmp_path / "ledger2.db")
    led2.set_global_daily_limit(0.30)

    class WithinGraceModels:
        def __init__(self):
            self.calls = 0
            self.wrapup_max_out = None

        def generate_content(self, model, contents, config):
            self.calls += 1
            if _is_wrapup_config(config):
                self.wrapup_max_out = config.max_output_tokens
                return _mk_response(text="Grace wrap-up findings saved.", prompt_tokens=1_000, thoughts_tokens=50, candidates_tokens=50)
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(sample)})],
                prompt_tokens=10_000,
                candidates_tokens=1_000,
                thoughts_tokens=20_000,  # Neon cost ~$0.345 -> crossed $0.30, well inside $0.80 grace
            )

    wg = WithinGraceModels()
    res2 = run_api_brain_task(
        task="Mid-task within-grace cap test",
        workspace=str(tmp_path),
        ledger=led2,
        client=SimpleNamespace(models=wg),
        checkpoints_dir=ckpt_dir,
    )
    assert res2["status"] == "daily_limit_reached_mid_task"
    assert res2["fallback_to_ultra"] is True
    assert wg.calls == 2
    assert wg.wrapup_max_out == 32768
    assert "Grace wrap-up findings saved." in res2["answer"]


def test_server_api_brain_run_forwards_all_upgrade_parameters(monkeypatch):
    import server

    captured = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return {"status": "ok", "stop_reason": "completed", "footer": "[Usage | mock]"}

    monkeypatch.setattr(server, "run_api_brain_task", fake_run)
    raw = server.api_brain_run(
        task="Inspect repo",
        model="carbon_high",
        workspace="/tmp",
        mode="plan",
        service_tier="flex",
        task_budget_usd=4.50,
        max_wall_sec=300,
        max_turns=120,
        max_output_tokens=8192,
        disable_tools=True,
        concise=True,
        resume_task_id="abc123",
        conversation_id="cid-1",
    )
    parsed = json.loads(raw)
    assert parsed["status"] == "ok"
    assert captured == {
        "task": "Inspect repo",
        "model_alias": "carbon_high",
        "workspace": "/tmp",
        "attachment_paths": None,
        "mode": "plan",
        "service_tier": "flex",
        "task_budget_usd": 4.50,
        "max_wall_sec": 300,
        "max_turns": 120,
        "max_output_tokens": 8192,
        "disable_tools": True,
        "concise": True,
        "resume_task_id": "abc123",
        "conversation_id": "cid-1",
    }

    # Omitting max_wall_sec must forward None so engine applies tier-aware default (900s Std / 1800s Flex)
    captured.clear()
    raw_default = server.api_brain_run(task="Default wall cap", service_tier="flex")
    assert json.loads(raw_default)["status"] == "ok"
    assert captured["max_wall_sec"] is None


def test_flex_default_wall_timeout_is_30_minutes_and_standard_is_15_minutes(tmp_path: Path, monkeypatch):
    import engine

    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "checkpoints"
    sample = tmp_path / "f.txt"
    sample.write_text("ok\n", encoding="utf-8")

    clock = {"t": 10_000.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["t"])

    def _run_with_step_deltas(deltas: list[float], *, service_tier: str, max_wall_sec: float | None = None):
        class TimedModels:
            def __init__(self):
                self.tool_turns = 0

            def generate_content(self, model, contents, config):
                if _is_wrapup_config(config):
                    return _mk_response(text="Wall timeout wrap-up.", thoughts_tokens=500)
                idx = self.tool_turns
                self.tool_turns += 1
                if idx < len(deltas):
                    clock["t"] += deltas[idx]
                    return _mk_response(
                        function_calls=[
                            SimpleNamespace(name="read_file", args={"path": str(sample), "start_line": idx + 1})
                        ],
                        thoughts_tokens=1000,
                    )
                return _mk_response(text="Completed within wall cap.", thoughts_tokens=1000)

        m = TimedModels()
        res = run_api_brain_task(
            task="Timed multi-turn work",
            workspace=str(tmp_path),
            service_tier=service_tier,
            max_wall_sec=max_wall_sec,
            ledger=led,
            client=SimpleNamespace(models=m),
            checkpoints_dir=ckpt_dir,
        )
        return res, m

    # 1) Standard tier default (900s = 15 min): stops after 950s elapsed
    r_std, m_std = _run_with_step_deltas([950.0, 10.0], service_tier="standard")
    assert r_std["stop_reason"] == "wall_timeout"
    assert r_std["max_wall_sec"] == 900.0
    assert m_std.tool_turns == 1

    # 2) Explicit Flex tier default (1800s = 30 min): survives 950s and finishes at 1400s!
    r_flex_ok, m_flex_ok = _run_with_step_deltas([950.0, 450.0], service_tier="flex")
    assert r_flex_ok["status"] == "ok"
    assert r_flex_ok["stop_reason"] == "completed"
    assert r_flex_ok["max_wall_sec"] == 1800.0
    assert m_flex_ok.tool_turns == 3

    # 3) Explicit Flex tier default (1800s = 30 min): stops cleanly once elapsed >= 1800s
    r_flex_to, m_flex_to = _run_with_step_deltas([950.0, 900.0, 10.0], service_tier="flex")
    assert r_flex_to["stop_reason"] == "wall_timeout"
    assert r_flex_to["max_wall_sec"] == 1800.0
    assert m_flex_to.tool_turns == 2  # Survived 950s, stopped at 1850s (>= 1800s)

    # 4) Explicit max_wall_sec override still wins even on Flex
    r_flex_override, m_flex_override = _run_with_step_deltas([70.0, 10.0], service_tier="flex", max_wall_sec=60)
    assert r_flex_override["stop_reason"] == "wall_timeout"
    assert r_flex_override["max_wall_sec"] == 60.0
    assert m_flex_override.tool_turns == 1

    # 5) Auto tier entering 80-100% Flex zone gets the 1800s (30 min) wall cap too
    led.record_call(
        task_id="seed_flex_zone",
        turn_idx=1,
        model_id="gemini-4-neon",
        thinking_level="xhigh",
        service_tier="standard",
        uncached_in_tokens=1,
        cached_in_tokens=0,
        output_tokens=1,
        thoughts_tokens=1,
        cost_usd=8.50,
    )
    assert led.decide_tier().tier == "flex"
    r_auto_flex, m_auto_flex = _run_with_step_deltas([1000.0, 850.0, 10.0], service_tier="auto")
    assert r_auto_flex["stop_reason"] == "wall_timeout"
    assert r_auto_flex["max_wall_sec"] == 1800.0
    assert m_auto_flex.tool_turns == 2  # Survived 1000s, stopped at 1850s (>= 1800s)


def test_search_files_skips_binary_and_oversized_files_and_respects_timeout(tmp_path: Path, monkeypatch):
    import tools_local

    # Force pure-Python fallback regardless of whether rg is installed
    monkeypatch.setattr(tools_local.shutil, "which", lambda _name: None)

    (tmp_path / "good.txt").write_text("needle_match_here\n", encoding="utf-8")
    (tmp_path / "video.mp4").write_bytes(b"needle_match_here\x00\x01\x02" * 100)
    (tmp_path / "raw.dat").write_bytes(b"header\x00needle_match_here")
    (tmp_path / "huge.log").write_text("x" * (tools_local.MAX_SEARCH_FILE_BYTES + 1024) + "\nneedle_match_here\n", encoding="utf-8")

    res = tools_local.tool_search_files("needle_match_here", directory=str(tmp_path))
    assert res["matches"] == 1
    assert "good.txt:1:needle_match_here" in res["output"]
    assert res["files_skipped"] >= 3
    assert "timed_out" not in res

    # Binary read_file is cleanly rejected
    rb = tools_local.tool_read_file(str(tmp_path / "video.mp4"))
    assert "binary" in rb["error"].lower()

    # Streaming read_file still reads text cleanly
    rt = tools_local.tool_read_file(str(tmp_path / "good.txt"))
    assert rt["total_lines"] == 1
    assert "needle_match_here" in rt["content"]

    # Timeout deadline stops pure-Python search cleanly
    calls = {"n": 0}
    orig_mono = tools_local.time.monotonic

    def fake_mono():
        calls["n"] += 1
        return 100.0 if calls["n"] == 1 else 200.0

    monkeypatch.setattr(tools_local.time, "monotonic", fake_mono)
    r_to = tools_local.tool_search_files("needle_match_here", directory=str(tmp_path), timeout_sec=1.0)
    assert r_to.get("timed_out") is True
    assert "1.0s safety limit" in r_to["note"]
    monkeypatch.setattr(tools_local.time, "monotonic", orig_mono)


# ---------------------------------------------------------------------------
# P0 / P1 / P2 Full Hardening Regression Tests (#1 through #18)
# ---------------------------------------------------------------------------


def test_p0_1_http_timeout_populated_and_flex_queue_timeout_auto_upgrades_without_second_flex_wait(
    tmp_path: Path, monkeypatch
):
    import engine

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "ckpts"

    # Part A: Flex timeout immediately upgrades Flex -> Standard in 1 Flex attempt (no 2nd 120s Flex wait!)
    class TimeoutFlexModels:
        def __init__(self):
            self.calls = []

        def generate_content(self, model, contents, config):
            to_ms = config.http_options.timeout if config.http_options else None
            self.calls.append((config.service_tier.value, to_ms))
            if len(self.calls) == 1:
                raise TimeoutError("httpx.ReadTimeout: Flex queue stalled")
            return _mk_response(text="Fast Standard recovery.", prompt_tokens=600, thoughts_tokens=1500)

    tm = TimeoutFlexModels()
    res = run_api_brain_task(
        task="Run flex with timeout",
        service_tier="flex",
        max_wall_sec=50,
        ledger=led,
        client=SimpleNamespace(models=tm),
        checkpoints_dir=ckpt_dir,
    )
    assert res["status"] == "ok"
    assert res["answer"] == "Fast Standard recovery."
    assert [t for t, _ in tm.calls] == ["flex", "standard"]
    assert tm.calls[0][1] is not None and 5_000 <= tm.calls[0][1] <= 55_000
    assert tm.calls[1][1] is not None and 5_000 <= tm.calls[1][1] <= 55_000
    assert res["flex_upgraded_to_standard"] is True
    assert "flex_queue_stall_timeout" in res["flex_upgrade_reason"]
    assert "Flex->Std" in res["footer"]

    # Part B: 2 consecutive slow Flex turns (>= FLEX_SLOW_TURN_SEC) auto-upgrade Turn 3 to Standard
    sample = tmp_path / "slow.txt"
    sample.write_text("hi\n", encoding="utf-8")
    clock = {"t": 5000.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["t"])

    class SlowFlexModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            n = len(self.tiers)
            if n <= 2:
                clock["t"] += 85.0  # >= 75s FLEX_SLOW_TURN_SEC
                return _mk_response(
                    function_calls=[SimpleNamespace(name="read_file", args={"path": str(sample), "start_line": n})],
                    thoughts_tokens=1000,
                )
            return _mk_response(text="Finished fast on Standard.", thoughts_tokens=1000)

    sm = SlowFlexModels()
    r_slow = run_api_brain_task(
        task="Slow flex latency test",
        workspace=str(tmp_path),
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=sm),
        checkpoints_dir=ckpt_dir,
    )
    assert r_slow["status"] == "ok"
    assert sm.tiers == ["flex", "flex", "standard"]
    assert r_slow["flex_upgraded_to_standard"] is True
    assert "flex_queue_latency_stall" in r_slow["flex_upgrade_reason"]


def test_p0_2_wrapup_preserves_tools_prefix_cache_uses_low_thinking_and_16384_tokens(tmp_path: Path, monkeypatch):
    import engine

    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "ckpts"
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    clock = {"t": 1000.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["t"])

    class InspectWrapupModels:
        def __init__(self):
            self.configs = []

        def generate_content(self, model, contents, config):
            self.configs.append(config)
            if _is_wrapup_config(config):
                return _mk_response(text="Complete un-truncated wrap-up report.", thoughts_tokens=200)
            clock["t"] += 120.0  # Triggers wall_timeout immediately (remaining wall <= 0)
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(tmp_path / "a.txt")})],
                thoughts_tokens=1000,
            )

    im = InspectWrapupModels()
    res = run_api_brain_task(
        task="Audit thoroughly",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        max_wall_sec=60,
        ledger=led,
        client=SimpleNamespace(models=im),
        checkpoints_dir=ckpt_dir,
    )
    assert res["stop_reason"] == "wall_timeout"
    assert len(im.configs) == 2
    main_cfg, wrap_cfg = im.configs[0], im.configs[1]
    assert wrap_cfg.tools == main_cfg.tools  # Byte-identical tool declarations preserve 95% cache!
    assert wrap_cfg.tool_config is None  # Primary wrap-up preserves tool_config=None for cache!
    assert wrap_cfg.thinking_config.thinking_level.value == "HIGH"
    assert wrap_cfg.max_output_tokens == 65536
    assert wrap_cfg.http_options.timeout == int(engine.WRAPUP_HTTP_TIMEOUT_SEC * 1000)


def test_p0_3_async_job_start_poll_progress_and_cancel_lifecycle(tmp_path: Path, monkeypatch):
    import threading
    import time as _time
    import server

    jobs_dir = tmp_path / "jobs"
    ckpts_dir = tmp_path / "ckpts"
    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("API_BRAIN_JOBS_DIR", str(jobs_dir))
    monkeypatch.setenv("API_BRAIN_CHECKPOINTS_DIR", str(ckpts_dir))

    jm = server.JobManager(jobs_dir=jobs_dir, checkpoints_dir=ckpts_dir)
    monkeypatch.setattr(server, "JOB_MANAGER", jm)

    # Part A: Start -> Poll progress -> Poll completion
    gate = threading.Event()
    started = threading.Event()

    def fake_runner_progress(**kwargs):
        cb = kwargs["progress_callback"]
        cb({"phase": "calling_api", "turn": 1, "active_service_tier": "standard", "cost_so_far_usd": 0.05})
        started.set()
        gate.wait(timeout=5.0)
        cb({"phase": "finished", "turn": 1, "cost_so_far_usd": 0.12})
        return {
            "status": "ok",
            "stop_reason": "completed",
            "task_id": kwargs["task_id_override"],
            "answer": "Async done!",
            "footer": "[Usage | mock]",
        }

    start_res = jm.start_job(task="Async test", runner=fake_runner_progress)
    assert start_res["status"] == "running"
    jid = start_res["job_id"]
    assert started.wait(timeout=2.0)

    mid = json.loads(server.api_brain_poll(job_id=jid, wait_sec=0))
    assert mid["status"] == "running"
    assert mid["current_turn"] == 1
    assert mid["cost_so_far_usd"] == 0.05
    assert (jobs_dir / f"{jid}.json").exists()

    gate.set()
    done = json.loads(server.api_brain_poll(job_id=jid, wait_sec=5))
    assert done["status"] == "ok"
    assert done["answer"] == "Async done!"
    assert done["job_id"] == jid

    # Part B: Cooperative cancellation kills running subprocess, skips wrap-up ($0 extra API), saves resumable checkpoint
    led = SpendLedger(tmp_path / "ledger.db")
    in_tool = threading.Event()

    class CancelModels:
        def __init__(self):
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            if self.calls == 1:
                in_tool.set()
                return _mk_response(
                    function_calls=[SimpleNamespace(name="run_command", args={"command": "sleep 30"})],
                    thoughts_tokens=500,
                )
            return _mk_response(text="Should never be called on cancel!", thoughts_tokens=500)

    cm = CancelModels()

    def real_engine_runner(**kwargs):
        return run_api_brain_task(
            task=kwargs["task"],
            model_alias=kwargs["model_alias"],
            workspace=str(tmp_path),
            ledger=led,
            client=SimpleNamespace(models=cm),
            checkpoints_dir=ckpts_dir,
            cancel_event=kwargs["cancel_event"],
            progress_callback=kwargs["progress_callback"],
            task_id_override=kwargs["task_id_override"],
        )

    c_start = jm.start_job(task="Long sleep", runner=real_engine_runner)
    cid_job = c_start["job_id"]
    assert in_tool.wait(timeout=3.0)
    _time.sleep(0.15)  # Let sleep 30 spawn

    c_res = json.loads(server.api_brain_cancel(job_id=cid_job))
    assert c_res["status"] == "cancelled"
    assert cid_job in c_res["cancelled_job_ids"]
    job_payload = c_res["jobs"][0]
    assert job_payload["stop_reason"] == "cancelled"
    assert cm.calls == 1  # Zero paid wrap-up turn on cancel!
    assert Path(job_payload["checkpoint_path"]).exists()
    assert job_payload["resume_task_id"] == cid_job

    # Part C: Disk fallback detects dead PID as interrupted with resume_task_id
    dead_jid = "deadjob12345"
    (ckpts_dir / f"{dead_jid}.json").write_text(json.dumps({"task_id": dead_jid}), encoding="utf-8")
    (jobs_dir / f"{dead_jid}.json").write_text(
        json.dumps({"status": "running", "job_id": dead_jid, "pid": 999_999_999}),
        encoding="utf-8",
    )
    polled_dead = json.loads(server.api_brain_poll(job_id=dead_jid, wait_sec=0))
    assert polled_dead["status"] == "interrupted"
    assert polled_dead["resume_task_id"] == dead_jid


def test_p1_4_resume_preserves_prior_summary_turns_archive_attachments_and_wall_bounds_cua(
    tmp_path: Path, monkeypatch
):
    import engine
    import tools_local

    led = SpendLedger(tmp_path / "ledger.db")
    led.set_global_daily_limit(50.0)
    ckpt_dir = tmp_path / "ckpts"
    att = tmp_path / "notes.txt"
    att.write_text("attachment_secret=777\n", encoding="utf-8")

    # Run 1 stops early via safety_turn_fuse with a rich wrap-up summary and relative attachment path
    class Run1Models:
        def generate_content(self, model, contents, config):
            if _is_wrapup_config(config):
                return _mk_response(text="RICH_RUN1_SUMMARY: verified milestones A and B.", thoughts_tokens=300)
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(att)})],
                thoughts_tokens=500,
            )

    r1 = run_api_brain_task(
        task="Inspect notes attachment",
        workspace=str(tmp_path),
        attachment_paths=["notes.txt"],  # Relative to workspace!
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=Run1Models()),
        checkpoints_dir=ckpt_dir,
    )
    assert r1["stop_reason"] == "safety_turn_fuse"
    tid = r1["resume_task_id"]
    saved1 = json.loads(Path(r1["checkpoint_path"]).read_text(encoding="utf-8"))
    assert saved1["attachment_paths"] == [str(att.resolve())]

    # Run 2 resumes (omitting attachment_paths), emits 2 tool calls including delegate_cua_to_ultra,
    # clamps delegate_cua_to_ultra timeout to remaining max_wall_sec, hits wall_timeout mid-batch
    # with 1:1 function_response parity, AND fails wrap-up with 503 -> must preserve RICH_RUN1_SUMMARY!
    seen_cua_timeouts = []

    def fake_cua_via_ultra(instruction, timeout_sec=240, workspace="", cancel_event=None):
        seen_cua_timeouts.append(timeout_sec)
        return {"executed_via": "mock", "exit_code": 0, "result": "ok"}

    monkeypatch.setattr(tools_local, "tool_cua_via_ultra", fake_cua_via_ultra)

    clock = {"t": 2000.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["t"])

    class Run2Models:
        def __init__(self):
            self.saw_attachment = False
            self.contents_on_wrapup = None

        def generate_content(self, model, contents, config):
            if _is_wrapup_config(config):
                self.contents_on_wrapup = contents
                raise RuntimeError("503 UNAVAILABLE on wrap-up")
            for p in contents[0].parts:
                if "attachment_secret=777" in (getattr(p, "text", None) or ""):
                    self.saw_attachment = True
            clock["t"] += 20.0  # 10s left out of 30s max_wall_sec -> CUA timeout must clamp <= 10s!
            return _mk_response(
                function_calls=[
                    SimpleNamespace(name="delegate_cua_to_ultra", args={"instruction": "click", "timeout_sec": 420}),
                    SimpleNamespace(name="read_file", args={"path": str(att)}),
                ],
                thoughts_tokens=500,
            )

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    m2 = Run2Models()
    r2 = run_api_brain_task(
        task="",
        resume_task_id=tid,
        max_wall_sec=30,
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=m2),
        checkpoints_dir=ckpt_dir,
    )
    assert m2.saw_attachment is True
    assert seen_cua_timeouts and seen_cua_timeouts[0] <= 10.5
    # Verify 1:1 function_call / function_response parity on wrap-up contents
    assert m2.contents_on_wrapup is not None
    fc_count = sum(1 for p in m2.contents_on_wrapup[-2].parts if getattr(p, "function_call", None))
    fr_count = sum(1 for p in m2.contents_on_wrapup[-1].parts if getattr(p, "function_response", None))
    assert fc_count == 2 and fr_count == 2

    # Archive seg1 exists and RICH_RUN1_SUMMARY is preserved in Run 2's summary & prior_summaries!
    assert (ckpt_dir / f"{tid}.seg1.json").exists()
    assert "RICH_RUN1_SUMMARY" in r2["answer"]
    saved2 = json.loads(Path(r2["checkpoint_path"]).read_text(encoding="utf-8"))
    assert "RICH_RUN1_SUMMARY" in saved2["summary"]
    assert saved2["prior_summaries"] and "RICH_RUN1_SUMMARY" in saved2["prior_summaries"][-1]["summary"]
    assert saved2["attachment_paths"] == [str(att.resolve())]
    assert len(saved2["conversation_turns"]) > len(saved1["conversation_turns"])


def test_p1_5_cua_subagent_skips_stop_hook_and_transcript_autodetect(tmp_path: Path, monkeypatch):
    import telemetry
    import tools_local
    from stop_telemetry_hook import evaluate_stop_hook

    # 1) tool_cua_via_ultra passes API_BRAIN_SUBAGENT=1, [API_BRAIN_CUA_SUBAGENT], and strips trailing footer
    captured = {}

    def fake_bounded(cmd, *, cwd=None, env=None, timeout_sec=120.0, cancel_event=None):
        captured["cmd"] = cmd
        captured["env"] = env
        return SimpleNamespace(
            returncode=0,
            stdout="Clicked Save.\n`[Usage | API: $0.000 (0 tok) · Daily: $0.00/$10.00 | Ultra: 1k tok turn]`",
            stderr="",
        )

    monkeypatch.setattr(tools_local, "_run_subprocess_bounded", fake_bounded)
    monkeypatch.setattr(tools_local, "AGY_BIN", str(tmp_path / "fake_agy"))
    (tmp_path / "fake_agy").write_text("#!/bin/sh\n", encoding="utf-8")

    cua_out = tools_local.tool_cua_via_ultra("Click save", workspace=str(tmp_path))
    assert captured["env"].get("API_BRAIN_SUBAGENT") == "1"
    assert "[API_BRAIN_CUA_SUBAGENT]" in captured["cmd"][2]
    assert cua_out["result"] == "Clicked Save."

    # 2) Stop hook immediately allows when API_BRAIN_SUBAGENT=1
    monkeypatch.setenv("API_BRAIN_SUBAGENT", "1")
    assert evaluate_stop_hook({"terminationReason": "NO_TOOL_CALL", "fullyIdle": True}) == {"decision": "allow"}
    monkeypatch.delenv("API_BRAIN_SUBAGENT", raising=False)

    # 3) Stop hook ALSO skips via transcript marker even when env var is NOT set (e.g. language_server daemon)
    cua_tp = tmp_path / "antigravity-cli" / "brain" / "cua-cid-1" / ".system_generated" / "logs" / "transcript.jsonl"
    cua_tp.parent.mkdir(parents=True)
    cua_tp.write_text(
        "\n".join(
            [
                json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "[API_BRAIN_CUA_SUBAGENT]\nClick save"}),
                json.dumps({"type": "PLANNER_RESPONSE", "content": "Clicked Save without footer."}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_hook = evaluate_stop_hook(
        {
            "conversationId": "cua-cid-1",
            "transcriptPath": str(cua_tp),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_hook == {"decision": "allow"}

    # 4) resolve_transcript_path never selects CUA subagent transcript over real GUI root chat
    gui_tp = tmp_path / "antigravity" / "brain" / "gui-root-1" / ".system_generated" / "logs" / "transcript.jsonl"
    gui_tp.parent.mkdir(parents=True)
    gui_tp.write_text(
        json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "Real user request"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(telemetry, "APP_DATA_DIRS", (tmp_path / "antigravity", tmp_path / "antigravity-cli"))
    resolved = telemetry.resolve_transcript_path()
    assert resolved == gui_tp


def test_p1_6_sqlite_connections_close_deterministically_and_chmod_wal_shm(tmp_path: Path):
    import sqlite3
    import stat

    led = SpendLedger(tmp_path / "ledger.db")
    with led._connect() as con:
        assert con.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        con.execute("SELECT 1")

    led.record_call(
        task_id="t_wal",
        turn_idx=1,
        model_id="gemini-4-neon",
        thinking_level="xhigh",
        service_tier="standard",
        uncached_in_tokens=10,
        cached_in_tokens=0,
        output_tokens=10,
        thoughts_tokens=10,
        cost_usd=0.01,
    )
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{led.db_path}{suffix}")
        if p.exists():
            assert stat.S_IMODE(p.stat().st_mode) == 0o600
    ck = led.checkpoint_wal("TRUNCATE")
    assert ck is not None and ck[0] == 0


def test_p2_7_search_files_rg_and_python_parity_exclusions_per_file_cap_and_regex_error(tmp_path: Path, monkeypatch):
    import stat
    import tools_local

    # Build directory with skipped dir, binary file, and single file with 30 matching lines
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.txt").write_text("match_token\n", encoding="utf-8")
    (tmp_path / "sample.db").write_bytes(b"match_token_before_nul\x00rest")
    many = tmp_path / "many.py"
    many.write_text("\n".join(f"def test_{i}(): pass  # match_token" for i in range(30)) + "\n", encoding="utf-8")

    # 1) Pure-Python path: skips node_modules & .db, returns all 30 matches on single-file search (not capped at 5!)
    monkeypatch.setattr(tools_local.shutil, "which", lambda _name: None)
    r_single = tools_local.tool_search_files(r"^def test_", directory=str(many), max_matches=80)
    assert r_single["matches"] == 30

    r_dir = tools_local.tool_search_files("match_token", directory=str(tmp_path), max_matches=80)
    assert r_dir["matches"] == 25  # Dynamic cap min(80, 25) per file on directory scan
    assert "node_modules" not in r_dir["output"]
    assert "sample.db" not in r_dir["output"]

    # 2) Fake rg script verifies glob exclusion flags, --max-count, and exit code 2 regex error reporting
    fake_rg = tmp_path / "fake_rg"
    fake_rg.write_text(
        "#!/bin/sh\n"
        "for arg in \"$@\"; do\n"
        "  if [ \"$arg\" = \"BAD[REGEX\" ]; then\n"
        "    echo 'regex parse error: unclosed bracket' >&2\n"
        "    exit 2\n"
        "  fi\n"
        "done\n"
        "printf '%s\\n' \"$@\"\n",
        encoding="utf-8",
    )
    fake_rg.chmod(fake_rg.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(tools_local.shutil, "which", lambda name: str(fake_rg) if name == "rg" else None)

    r_rg_ok = tools_local.tool_search_files("match_token", directory=str(tmp_path), max_matches=80)
    assert "!node_modules" in r_rg_ok["output"]
    assert "!*.db" in r_rg_ok["output"]
    assert "--max-count" in r_rg_ok["output"]

    r_rg_err = tools_local.tool_search_files("BAD[REGEX", directory=str(tmp_path))
    assert "error" in r_rg_err and "regex parse error" in r_rg_err["error"]


def test_p2_8_and_11_cross_session_telemetry_isolation_and_midnight_boundary(tmp_path: Path):
    from datetime import datetime, timezone
    from telemetry import compute_turn_stats, query_api_turn_usage

    led = SpendLedger(tmp_path / "ledger.db")

    # Chat B records paid API call right now
    led.record_call(
        task_id="chat_b_task",
        turn_idx=1,
        model_id="gemini-4-carbon",
        thinking_level="high",
        service_tier="standard",
        uncached_in_tokens=10_000,
        cached_in_tokens=0,
        output_tokens=1_000,
        thoughts_tokens=2_000,
        cost_usd=0.25,
        conversation_id="chat-b",
    )

    # Chat A runs an Ultra-only ($0) turn in the exact same time window
    tp_a = tmp_path / "chat_a.jsonl"
    now_iso = datetime.now(timezone.utc).isoformat()
    tp_a.write_text(
        "\n".join(
            [
                json.dumps({"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-08T00:00:00Z", "content": "hi"}),
                json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-08T00:00:01Z", "input_tokens": 500, "output_tokens": 50, "content": "hello"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    st_a = compute_turn_stats(conversation_id="chat-a", transcript_path=str(tp_a), ledger=led)
    assert st_a["api"]["turns"] == 0
    assert st_a["api"]["cost_usd"] == 0.0
    assert "API: $0.000 (0 tok)" in st_a["footer"]

    # Same-chat multi-call (plan + verify) sums accurately for chat-b
    led.record_call(
        task_id="chat_b_verify",
        turn_idx=1,
        model_id="gemini-4-carbon",
        thinking_level="high",
        service_tier="standard",
        uncached_in_tokens=5_000,
        cached_in_tokens=0,
        output_tokens=500,
        thoughts_tokens=1_000,
        cost_usd=0.10,
        conversation_id="chat-b",
    )
    st_b = compute_turn_stats(conversation_id="chat-b", transcript_path=str(tp_a), ledger=led)
    assert st_b["api"]["turns"] == 2
    assert abs(st_b["api"]["cost_usd"] - 0.35) < 1e-4

    # Cross-midnight rollover (P2 #11): call logged on yesterday's day_local but >= since_ts_utc is still included!
    with led._connect() as con:
        con.execute(
            """
            INSERT INTO api_calls(
                ts_utc, day_local, task_id, turn_idx, model_id, thinking_level,
                service_tier, uncached_in_tokens, cached_in_tokens, output_tokens,
                thoughts_tokens, cost_usd, task_preview, conversation_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                "2026-12-07",  # Previous local day!
                "midnight_task",
                1,
                "gemini-4-neon",
                "xhigh",
                "standard",
                1000,
                0,
                100,
                200,
                0.08,
                "midnight test",
                "chat-midnight",
            ),
        )
    q_mid = query_api_turn_usage(led, since_ts_utc="2026-12-08T00:00:00Z", conversation_id="chat-midnight")
    assert q_mid["api_turns"] == 1
    assert abs(q_mid["cost_usd"] - 0.08) < 1e-6


def test_p2_9_extract_visible_text_never_triggers_genai_non_text_warning(caplog):
    import logging
    from google.genai import types
    from engine import extract_visible_text

    resp = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_function_call(name="read_file", args={"path": "x.py"})],
                )
            )
        ]
    )
    with caplog.at_level(logging.WARNING, logger="google_genai.types"):
        txt = extract_visible_text(resp)
    assert txt == ""
    assert not any("non-text parts" in rec.getMessage() for rec in caplog.records)


def test_p2_10_and_16_ping_unique_task_id_timeout_error_handling_and_keychain_cache(tmp_path: Path, monkeypatch):
    import ledger as ledger_mod
    import server

    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("API_BRAIN_GEMINI_API_KEY", "test-fake-key")

    captured_configs = []

    class FakePingModels:
        def __init__(self, fail_first=False):
            self.fail_first = fail_first
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            captured_configs.append(config)
            if self.fail_first and self.calls == 1:
                raise RuntimeError("503 UNAVAILABLE")
            return _mk_response(text="API_BRAIN_LIVE_OK 391", prompt_tokens=100, thoughts_tokens=100, candidates_tokens=10)

    monkeypatch.setattr(server.genai, "Client", lambda api_key: SimpleNamespace(models=FakePingModels(fail_first=True)))
    p1 = json.loads(server.api_brain_ping(model="neon_xhigh", service_tier="flex", conversation_id="cid-ping"))
    assert p1["status"] == "ok"
    assert p1["flex_upgraded_to_standard"] is True
    assert p1["task_id"].startswith("ping_")
    assert captured_configs[0].http_options.timeout == server.PING_HTTP_TIMEOUT_MS

    monkeypatch.setattr(server.genai, "Client", lambda api_key: SimpleNamespace(models=FakePingModels(fail_first=False)))
    p2 = json.loads(server.api_brain_ping(model="neon_xhigh", service_tier="standard", conversation_id="cid-ping"))
    assert p2["status"] == "ok"
    assert p2["task_id"] != p1["task_id"]

    # Unrecoverable error returns structured JSON instead of raising
    class BrokenModels:
        def generate_content(self, model, contents, config):
            raise RuntimeError("401 PERMISSION_DENIED")

    monkeypatch.setattr(server.genai, "Client", lambda api_key: SimpleNamespace(models=BrokenModels()))
    p_err = json.loads(server.api_brain_ping(conversation_id="cid-ping"))
    assert p_err["status"] == "api_error"
    assert "401" in p_err["error"]

    # Keychain TTL cache + timeout=5.0
    monkeypatch.delenv("API_BRAIN_GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ledger_mod.clear_api_key_cache()
    sec_calls = []

    def fake_sec_run(cmd, **kwargs):
        sec_calls.append((cmd, kwargs.get("timeout")))
        return SimpleNamespace(returncode=0, stdout="cached-key-xyz\n", stderr="")

    monkeypatch.setattr(ledger_mod.subprocess, "run", fake_sec_run)
    assert ledger_mod.get_api_key() == "cached-key-xyz"
    assert ledger_mod.get_api_key() == "cached-key-xyz"
    assert len(sec_calls) == 1  # Served from 60s TTL cache on 2nd call!
    assert sec_calls[0][1] == ledger_mod.KEYCHAIN_TIMEOUT_SEC
    ledger_mod.clear_api_key_cache()


def test_p2_12_stop_hook_rejects_mid_body_usage_mention_without_trailing_footer(tmp_path: Path, monkeypatch):
    from stop_telemetry_hook import evaluate_stop_hook

    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    tp = tmp_path / "prose.jsonl"
    lines = [
        {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-08T16:00:00Z", "content": "explain hook"},
        {
            "type": "PLANNER_RESPONSE",
            "input_tokens": 500,
            "cache_read_tokens": 0,
            "output_tokens": 100,
            "content": (
                "The hook checks whether `[Usage | ...]` appears at the end.\n"
                "Let me know if you want to adjust anything else.\n"
                "Happy to help!\n"
                "That concludes the explanation."
            ),
        },
    ]
    tp.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    # Mid-body mention without trailing footer must NOT bypass the Stop hook!
    res = evaluate_stop_hook(
        {
            "conversationId": "prose-cid",
            "transcriptPath": str(tp),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res["decision"] == "continue"

    # Once true trailing footer is appended -> allow!
    lines[-1]["content"] += "\n\n`[Usage | API: $0.000 (0 tok) · Daily: $0.00/$10.00 (0.0%, Flex@80%) | Ultra: 600 tok turn (100 out) · 600 sess]`"
    tp.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    res_ok = evaluate_stop_hook(
        {
            "conversationId": "prose-cid",
            "transcriptPath": str(tp),
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        }
    )
    assert res_ok == {"decision": "allow"}


def test_p2_13_14_17_18_session_pin_process_group_kill_broken_symlink_and_api_error_checkpoint(
    tmp_path: Path, monkeypatch
):
    import os
    import time as _time
    import engine
    import server
    import tools_local

    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))

    # 1) Session pin set / get / status / clear (P2 #13)
    pin_res = json.loads(
        server.api_brain_session_pin(
            conversation_id="sticky-cid",
            model="carbon",
            mode="full",
            service_tier="flex",
        )
    )
    assert pin_res["status"] == "pinned"
    assert pin_res["session_pin"]["model_alias"] == "carbon_high"
    assert pin_res["session_pin"]["service_tier"] == "flex"

    st = json.loads(server.api_brain_status(conversation_id="sticky-cid"))
    assert st["session_pin"]["model_alias"] == "carbon_high"
    assert "server_version" in st and "active_jobs" in st

    clr = json.loads(server.api_brain_session_pin(conversation_id="sticky-cid", clear=True))
    assert clr["status"] == "cleared" and clr["existed"] is True and clr["session_pin"] is None

    # 2) Process-group termination kills grandchild on run_command timeout (P2 #14)
    pid_file = tmp_path / "child.pid"
    cmd = f"sleep 30 & echo $! > {pid_file}; wait"
    r_cmd = tools_local.tool_run_command(cmd, cwd=str(tmp_path), timeout_sec=1.0)
    assert "timed out" in r_cmd["error"].lower()
    _time.sleep(0.2)
    if pid_file.exists():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)

    # 3) tool_list_dir survives broken symlinks cleanly (P2 #17)
    d = tmp_path / "dir_with_broken"
    d.mkdir()
    (d / "good.txt").write_text("ok\n", encoding="utf-8")
    (d / "broken_link").symlink_to(tmp_path / "does_not_exist_target")
    ld = tools_local.tool_list_dir(str(d))
    assert "error" not in ld
    by_name = {e["name"]: e for e in ld["entries"]}
    assert by_name["good.txt"]["kind"] == "file"
    assert by_name["broken_link"]["kind"] == "symlink"

    # 4) Multi-turn api_error saves resumable checkpoint AND transient-only Flex upgrade resets on resume (P2 #18)
    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "ckpts"

    class FailOnTurn2Models:
        def __init__(self):
            self.calls = 0

        def generate_content(self, model, contents, config):
            self.calls += 1
            if self.calls == 1:
                return _mk_response(
                    function_calls=[SimpleNamespace(name="read_file", args={"path": str(d / "good.txt")})],
                    thoughts_tokens=500,
                )
            raise RuntimeError("400 INVALID_ARGUMENT mid-task")

    r_err = run_api_brain_task(
        task="Mid-task error checkpoint test",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=FailOnTurn2Models()),
        checkpoints_dir=ckpt_dir,
    )
    assert r_err["status"] == "api_error"
    assert r_err["turns"] == 1
    assert r_err["resume_task_id"] == r_err["task_id"]
    assert Path(r_err["checkpoint_path"]).exists()

    # Transient-only Flex upgrade checkpoint resumes on Flex (-50%) instead of staying permanently locked to Standard
    transient_ckpt = {
        "version": 2,
        "task_id": "flexreset01",
        "task": "Flex transient resume",
        "model_alias": "neon_xhigh",
        "mode": "full",
        "service_tier": "flex",
        "flex_upgraded_to_standard": True,
        "flex_upgrade_reason": "flex_transient_error: 503 UNAVAILABLE",
        "workspace": str(tmp_path),
        "turns_run": 3,
        "task_cost_usd": 0.10,
        "stop_reason": "wall_timeout",
        "summary": "Prior progress.",
        "tool_history": [],
        "conversation_turns": [],
    }
    engine.save_checkpoint(ckpt_dir, transient_ckpt)

    seen_resume_tiers = []

    class ResumeFlexModels:
        def generate_content(self, model, contents, config):
            seen_resume_tiers.append(config.service_tier.value)
            return _mk_response(text="Resumed back on Flex!", thoughts_tokens=500)

    r_res = run_api_brain_task(
        task="",
        resume_task_id="flexreset01",
        ledger=led,
        client=SimpleNamespace(models=ResumeFlexModels()),
        checkpoints_dir=ckpt_dir,
    )
    assert r_res["status"] == "ok"
    assert seen_resume_tiers == ["flex"]


def test_p2_14_backgrounded_grandchild_killed_on_timeout(tmp_path: Path):
    import os
    import random
    import subprocess
    import time as _time
    import tools_local

    # N8: short (60-120s) per-run unique fractional sleeps + PID-file verification (no fixed markers or 8-hour leaks)
    tag = f"{os.getpid() % 1000:03d}{random.randint(100, 999)}"
    dur1 = f"{random.randint(70, 95)}.{tag}"
    dur2 = f"{random.randint(96, 118)}.{tag}"
    pat1 = f"sleep {dur1}"
    pat2 = f"sleep {dur2}"
    pid1_file = tmp_path / "g1.pid"
    pid2_file = tmp_path / "g2.pid"

    try:
        r1 = tools_local.tool_run_command(
            f"sleep {dur1} & echo $! > {pid1_file}; echo started",
            cwd=str(tmp_path),
            timeout_sec=1.0,
        )
        assert "timed out" in r1["error"].lower()
        _time.sleep(0.15)
        if pid1_file.exists():
            p1 = int(pid1_file.read_text(encoding="utf-8").strip())
            with pytest.raises(ProcessLookupError):
                os.kill(p1, 0)
        chk1 = subprocess.run(["pgrep", "-f", pat1], capture_output=True, text=True)
        assert chk1.returncode == 1, f"Backgrounded grandchild survived timeout: {chk1.stdout}"

        r2 = tools_local.tool_run_command(
            f"(trap '' TERM; sleep {dur2}) & echo $! > {pid2_file}; echo started",
            cwd=str(tmp_path),
            timeout_sec=1.0,
        )
        assert "timed out" in r2["error"].lower()
        _time.sleep(0.15)
        if pid2_file.exists():
            p2 = int(pid2_file.read_text(encoding="utf-8").strip())
            with pytest.raises(ProcessLookupError):
                os.kill(p2, 0)
        chk2 = subprocess.run(["pgrep", "-f", pat2], capture_output=True, text=True)
        assert chk2.returncode == 1, f"SIGTERM-ignoring backgrounded grandchild survived timeout: {chk2.stdout}"
    finally:
        for pat in (pat1, pat2):
            subprocess.run(["pkill", "-9", "-f", pat], capture_output=True)


def test_p2_14_backgrounded_grandchild_killed_on_cancel(tmp_path: Path):
    import os
    import random
    import subprocess
    import threading
    import time as _time
    import tools_local

    tag = f"{os.getpid() % 1000:03d}{random.randint(100, 999)}"
    dur = f"{random.randint(70, 115)}.{tag}"
    pat = f"sleep {dur}"
    pid_file = tmp_path / "g_cancel.pid"
    cancel_ev = threading.Event()
    holder: dict[str, dict] = {}

    def _run():
        holder["res"] = tools_local.tool_run_command(
            f"sleep {dur} & echo $! > {pid_file}; echo started",
            cwd=str(tmp_path),
            timeout_sec=15.0,
            cancel_event=cancel_ev,
        )

    th = threading.Thread(target=_run, daemon=True)
    try:
        th.start()
        deadline = _time.monotonic() + 5.0
        child_pid = None
        while _time.monotonic() < deadline:
            if pid_file.exists():
                raw = pid_file.read_text(encoding="utf-8").strip()
                if raw.isdigit():
                    child_pid = int(raw)
                    break
            _time.sleep(0.05)
        assert child_pid is not None, "Backgrounded grandchild never started"
        _time.sleep(0.15)

        cancel_ev.set()
        th.join(timeout=5.0)
        assert not th.is_alive(), "Cancelled tool_run_command thread did not exit promptly"
        assert holder["res"].get("cancelled") is True

        _time.sleep(0.15)
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
        chk = subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True)
        assert chk.returncode == 1, f"Backgrounded grandchild survived cancel: {chk.stdout}"
    finally:
        cancel_ev.set()
        th.join(timeout=2.0)
        subprocess.run(["pkill", "-9", "-f", pat], capture_output=True)


def test_v210_n3_streaming_reassembly_signatures_parallel_tools_and_usage(tmp_path: Path):
    import engine

    led = SpendLedger(tmp_path / "ledger.db")
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f1.write_text("alpha=1\n", encoding="utf-8")
    f2.write_text("beta=2\n", encoding="utf-8")

    progress_events: list[dict] = []
    seen_configs: list[Any] = []
    seen_history_lengths: list[int] = []
    seen_turn2_parts: list[Any] = []

    class StreamModels:
        def __init__(self):
            self.calls = 0

        def generate_content_stream(self, model, contents, config):
            self.calls += 1
            seen_configs.append(config)
            seen_history_lengths.append(len(contents))
            if self.calls == 1:
                # Turn 1: unsigned thought summary + 2 parallel function calls in separate chunks + signed empty trailing part
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[types.Part(text="Thinking step 1... ", thought=True)],
                            )
                        )
                    ]
                )
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[types.Part(text="Thinking step 2.", thought=True)],
                            )
                        )
                    ]
                )
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part(
                                        function_call=types.FunctionCall(name="read_file", args={"path": str(f1)}),
                                        thought_signature=b"sig-fc-1",
                                    )
                                ],
                            )
                        )
                    ]
                )
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part(
                                        function_call=types.FunctionCall(name="read_file", args={"path": str(f2)}),
                                        thought_signature=b"sig-fc-2",
                                    ),
                                    types.Part(text="", thought_signature=b"sig-trailing"),
                                ],
                            ),
                            finish_reason=types.FinishReason.STOP,
                        )
                    ],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=1500,
                        cached_content_token_count=0,
                        candidates_token_count=60,
                        thoughts_token_count=500,
                        total_token_count=2060,
                    ),
                )
            else:
                # Inspect model turn 1 stored in contents[1]: unsigned thoughts stripped, signed parts preserved!
                seen_turn2_parts.extend(contents[1].parts)
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text="Hello ")])
                        )
                    ]
                )
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text="world! alpha=1, beta=2.")]),
                            finish_reason=types.FinishReason.STOP,
                        )
                    ],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=1800,
                        cached_content_token_count=1200,
                        candidates_token_count=30,
                        thoughts_token_count=400,
                        total_token_count=2230,
                    ),
                )

    sm = StreamModels()
    res = run_api_brain_task(
        task="Read both files and summarize.",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=sm, close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts",
        progress_callback=progress_events.append,
    )
    assert res["status"] == "ok"
    assert res["answer"] == "Hello world! alpha=1, beta=2."
    assert res["turns"] == 2
    assert res["tool_calls"] == 2
    assert res["tokens"]["thinking"] == 900
    assert res["tokens"]["visible_output"] == 90

    # Verify streaming HttpOptions exact integer X-Server-Timeout header & include_thoughts=True
    cfg0 = seen_configs[0]
    assert cfg0.thinking_config.include_thoughts is True
    assert "X-Server-Timeout" in cfg0.http_options.headers
    assert cfg0.http_options.headers["X-Server-Timeout"].isdigit()
    assert cfg0.http_options.retry_options is None

    # Verify unsigned thought summaries were stripped from history while ALL signed parts were preserved
    assert not any(getattr(p, "thought", False) and getattr(p, "thought_signature", None) is None for p in seen_turn2_parts)
    sigs = [getattr(p, "thought_signature", None) for p in seen_turn2_parts if getattr(p, "thought_signature", None)]
    assert sigs == [b"sig-fc-1", b"sig-fc-2", b"sig-trailing"]

    # Verify streaming progress heartbeat was emitted
    stream_evs = [e for e in progress_events if e.get("phase") == "streaming"]
    assert stream_evs and stream_evs[0]["chunks_received"] >= 1


def test_v210_n3_streaming_errors_flex_timeout_incomplete_and_remote_protocol(tmp_path: Path, monkeypatch):
    import engine

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    led = SpendLedger(tmp_path / "ledger.db")

    # 1) Flex ReadTimeout before first chunk -> immediate upgrade to Standard + upgrading_flex_to_standard event
    evs1: list[dict] = []

    class FlexTimeoutStream:
        def __init__(self):
            self.tiers = []

        def generate_content_stream(self, model, contents, config):
            t = config.service_tier.value
            self.tiers.append(t)
            if t == "flex":
                raise httpx2.ReadTimeout("Flex queue read timeout")
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[types.Part(text="Recovered on Standard.")]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=500, candidates_token_count=10, thoughts_token_count=300, total_token_count=810
                ),
            )

    ft = FlexTimeoutStream()
    r1 = run_api_brain_task(
        task="Flex stream timeout failover test",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=ft, close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts",
        progress_callback=evs1.append,
    )
    assert r1["status"] == "ok"
    assert ft.tiers == ["flex", "standard"]
    assert any(e.get("phase") == "upgrading_flex_to_standard" for e in evs1)

    # 2) Mid-stream httpx2.RemoteProtocolError -> treated as transient, emits retrying_api, succeeds on attempt 2
    evs2: list[dict] = []

    class RemoteProtoStream:
        def __init__(self):
            self.attempts = 0

        def generate_content_stream(self, model, contents, config):
            self.attempts += 1
            if self.attempts == 1:
                yield types.GenerateContentResponse(
                    candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="partial")]))]
                )
                raise httpx2.RemoteProtocolError("peer closed connection without sending complete message body")
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[types.Part(text="Complete after retry.")]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=500, candidates_token_count=10, thoughts_token_count=300, total_token_count=810
                ),
            )

    rp = RemoteProtoStream()
    r2 = run_api_brain_task(
        task="RemoteProtocolError retry test",
        service_tier="standard",
        ledger=led,
        client=SimpleNamespace(models=rp, close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts",
        progress_callback=evs2.append,
    )
    assert r2["status"] == "ok"
    assert r2["answer"] == "Complete after retry."
    assert rp.attempts == 2
    assert any(e.get("phase") == "retrying_api" and e.get("attempt") == 2 for e in evs2)

    # 3) Clean stream end with finish_reason=None and no function_calls -> StreamIncompleteError -> retried!
    class IncompleteEndStream:
        def __init__(self):
            self.attempts = 0

        def generate_content_stream(self, model, contents, config):
            self.attempts += 1
            if self.attempts == 1:
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text="Truncated half answer...")]),
                            finish_reason=None,
                        )
                    ]
                )
                return
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[types.Part(text="Full verified answer.")]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=500, candidates_token_count=10, thoughts_token_count=300, total_token_count=810
                ),
            )

    inc = IncompleteEndStream()
    r3 = run_api_brain_task(
        task="Incomplete stream end test",
        service_tier="standard",
        ledger=led,
        client=SimpleNamespace(models=inc, close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r3["status"] == "ok"
    assert r3["answer"] == "Full verified answer."
    assert inc.attempts == 2


def test_v210_n3_streaming_watchdog_unblocks_real_stalled_local_socket(tmp_path: Path, monkeypatch):
    """Offline proof using REAL google.genai.Client (aio + httpx2) that cancel and idle_timeout unblock a stalled SSE read immediately."""
    import http.server
    import socketserver
    import threading
    import time as _time
    import engine

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    monkeypatch.setattr(engine, "STANDARD_STREAM_IDLE_SEC", 0.7)
    monkeypatch.setattr(engine, "STANDARD_SERVER_TIMEOUT_SEC", 5.0)
    monkeypatch.setattr(engine, "MIN_HTTP_TIMEOUT_SEC", 0.5)

    release_server = threading.Event()

    class StallingHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.flush()
            # Stall indefinitely after headers (exact Dec 8 failure mode)
            release_server.wait(timeout=15.0)

        def log_message(self, format, *args):
            return

    class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = ThreadedTCPServer(("127.0.0.1", 0), StallingHandler)
    port = srv.server_address[1]
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()

    try:
        led = SpendLedger(tmp_path / "ledger.db")

        # 1) Cross-thread cancel against REAL google.genai.Client.aio streaming read
        cancel_ev = threading.Event()
        real_client_1 = genai.Client(
            api_key="dummy-local-key",
            http_options=types.HttpOptions(base_url=f"http://127.0.0.1:{port}"),
        )
        t0 = _time.monotonic()
        threading.Timer(0.35, cancel_ev.set).start()
        try:
            res_cancel = run_api_brain_task(
                task="Stalled socket cancel probe",
                service_tier="standard",
                ledger=led,
                client=real_client_1,
                checkpoints_dir=tmp_path / "ckpts",
                cancel_event=cancel_ev,
            )
        finally:
            real_client_1.close()
        elapsed_cancel = _time.monotonic() - t0
        assert res_cancel["stop_reason"] == "cancelled"
        assert elapsed_cancel < 2.5, f"Cancel took too long ({elapsed_cancel:.2f}s) — async watchdog did not unblock!"

        # 2) Watchdog idle_timeout against REAL google.genai.Client.aio streaming read (2 attempts x ~0.7s < 3.5s)
        real_client_2 = genai.Client(
            api_key="dummy-local-key",
            http_options=types.HttpOptions(base_url=f"http://127.0.0.1:{port}"),
        )
        t1 = _time.monotonic()
        try:
            res_idle = run_api_brain_task(
                task="Stalled socket idle timeout probe",
                service_tier="standard",
                ledger=led,
                client=real_client_2,
                checkpoints_dir=tmp_path / "ckpts",
            )
        finally:
            real_client_2.close()
        elapsed_idle = _time.monotonic() - t1
        assert res_idle["status"] == "api_error"
        assert "idle_timeout" in res_idle["error"] or "timeout" in res_idle["error"].lower()
        assert elapsed_idle < 4.0, f"Watchdog idle timeout took too long ({elapsed_idle:.2f}s)!"
    finally:
        release_server.set()
        srv.shutdown()
        srv.server_close()


def test_v210_n1_n2_n5_n6_no_hot_reload_staleness_maintenance_and_sync_clamp(tmp_path: Path, monkeypatch):
    import os
    import time
    import server

    # N1 + N2: auto hot-reload removed completely
    assert not hasattr(server, "_maybe_hot_reload")

    # N5: server_version 2.1.0, start timestamp, google-genai version, code_stale (excluding stop_telemetry_hook.py)
    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    st = json.loads(server.api_brain_status())
    assert st["server_version"] == "2.4.0"
    assert st["server_started_at_utc"]
    assert st["google_genai_version"] and st["google_genai_version"] != "unknown"
    assert st["code_stale"] is False
    assert st["stale_files"] == []
    tracked_names = {p.name for p, _ in server._STARTUP_MODULE_HASHES.values()}
    assert "stop_telemetry_hook.py" not in tracked_names
    assert {"server.py", "engine.py", "ledger.py", "tools_local.py", "telemetry.py"}.issubset(tracked_names)

    # Simulate hash mismatch on one tracked module -> code_stale flips True
    orig_hashes = dict(server._STARTUP_MODULE_HASHES)
    try:
        eng_path, _ = orig_hashes["engine"]
        monkeypatch.setitem(server._STARTUP_MODULE_HASHES, "engine", (eng_path, "0" * 64))
        st_stale = json.loads(server.api_brain_status())
        assert st_stale["code_stale"] is True
        assert "engine.py" in st_stale["stale_files"]
    finally:
        server._STARTUP_MODULE_HASHES.clear()
        server._STARTUP_MODULE_HASHES.update(orig_hashes)

    # Maintenance lock pauses new api_brain_start / api_brain_run / api_brain_ping cleanly,
    # surfaces maintenance_in_progress in status, and auto-expires once expires_epoch passes.
    maint_file = tmp_path / "maintenance.lock"
    maint_file.write_text(json.dumps({"pid": os.getpid(), "expires_epoch": time.time() + 120, "reason": "deploying v2.1.0"}), encoding="utf-8")
    monkeypatch.setenv("API_BRAIN_MAINTENANCE_FILE", str(maint_file))
    st_maint = json.loads(server.api_brain_status())
    assert st_maint["maintenance_in_progress"] is True
    m_start = json.loads(server.api_brain_start(task="Blocked during deploy"))
    m_run = json.loads(server.api_brain_run(task="Blocked during deploy"))
    m_ping = json.loads(server.api_brain_ping())
    assert m_start["status"] == "maintenance_in_progress"
    assert m_run["status"] == "maintenance_in_progress"
    assert m_ping["status"] == "maintenance_in_progress"
    # Expired lock auto-clears
    maint_file.write_text(json.dumps({"pid": os.getpid(), "expires_epoch": time.time() - 10, "reason": "expired"}), encoding="utf-8")
    st_expired = json.loads(server.api_brain_status())
    assert st_expired["maintenance_in_progress"] is False
    if maint_file.exists():
        maint_file.unlink()

    # N6: blocking api_brain_run clamps max_wall_sec to MAX_SYNC_RUN_WALL_SEC (1800)
    captured = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return {"status": "ok", "stop_reason": "completed", "footer": "[Usage | mock]"}

    monkeypatch.setattr(server, "run_api_brain_task", fake_run)
    server.api_brain_run(task="Clamp check", max_wall_sec=3600)
    assert captured["max_wall_sec"] == 1800


def test_v210_n11_flex_trivial_prompt_skips_rerun_but_long_output_catches_collapse(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")

    # 1) Trivial single-turn prompt ("What is 17 times 3?") with 1268 static prompt tokens & 32 thoughts stays on Flex
    class TrivialModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            return _mk_response(text="51", prompt_tokens=1268, thoughts_tokens=32, candidates_tokens=3)

    tm = TrivialModels()
    r1 = run_api_brain_task(
        task="What is 17 times 3? Reply with only the number.",
        model_alias="carbon_high",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=tm),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r1["status"] == "ok"
    assert r1["answer"] == "51"
    assert tm.tiers == ["flex"]
    assert r1["flex_upgraded_to_standard"] is False

    # 2) Short prompt asking for long output (>= 1500 chars) with collapsed thoughts (<200) DOES upgrade & rerun!
    class LongOutputCollapsedModels:
        def __init__(self):
            self.tiers = []

        def generate_content(self, model, contents, config):
            self.tiers.append(config.service_tier.value)
            if len(self.tiers) == 1:
                return _mk_response(text="A" * 1600, prompt_tokens=1268, thoughts_tokens=32, candidates_tokens=400)
            return _mk_response(text="Deep Standard spec.", prompt_tokens=1268, thoughts_tokens=2400, candidates_tokens=400)

    lm = LongOutputCollapsedModels()
    r2 = run_api_brain_task(
        task="Write a full design spec.",
        model_alias="carbon_high",
        service_tier="flex",
        ledger=led,
        client=SimpleNamespace(models=lm),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert r2["status"] == "ok"
    assert r2["answer"] == "Deep Standard spec."
    assert lm.tiers == ["flex", "standard"]
    assert "flex_thinking_collapse" in r2["flex_upgrade_reason"]


def test_v210_n13_n14_rg_no_ignore_regex_fallback_and_run_cmd_desc(tmp_path: Path, monkeypatch):
    import engine
    import subprocess
    import tools_local

    # N13: verify --no-ignore is passed to rg AND Rust-regex exit-2 error falls back to Python re.compile
    (tmp_path / "sample.txt").write_text("foo_bar\nfoo_baz\n", encoding="utf-8")
    seen_cmds: list[list[str]] = []

    def fake_run_sub(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 2, "", "regex parse error:\n    look-around, including look-ahead and look-behind, is not supported")

    monkeypatch.setattr(tools_local, "_find_rg", lambda: "/fake/rg")
    monkeypatch.setattr(tools_local, "_run_subprocess_bounded", fake_run_sub)

    res = tools_local.tool_search_files(r"foo_(?=bar)", directory=str(tmp_path))
    assert seen_cmds and "--no-ignore" in seen_cmds[0]
    assert "error" not in res
    assert res["matches"] == 1
    assert "foo_bar" in res["output"]

    # N14: run_command description documents process-group kill & open-stdout blocking identically across modes
    for mode in ("full", "verify"):
        decls = {d.name: d for d in engine.get_tools_for_mode(mode)[0].function_declarations}
        desc = decls["run_command"].description.lower()
        assert "process group" in desc and "stdout" in desc


def test_v211_turn_fuse_3x_and_402_non_transient():
    import engine
    import server

    assert server.SERVER_VERSION == "2.4.0"
    assert engine.DEFAULT_MAX_TURNS == 450
    assert engine.MAX_TURNS_UPPER_BOUND == 600
    assert engine._is_transient_api_error(
        RuntimeError("402 RESOURCE_EXHAUSTED: Your prepayment credits are depleted.")
    ) is False
    assert engine._is_transient_api_error(
        RuntimeError("429 RESOURCE_EXHAUSTED: rate limit exceeded")
    ) is True


def test_v212_fix1_structured_replay_thought_signatures_and_no_double_duplication_across_two_resumes(tmp_path: Path):
    import engine

    # 1) _serialize_contents preserves >32 KB tool outputs verbatim, signed thought=True parts, and signed text parts
    big_output = "LINE_DATA_0123456789\n" * 2000  # 42,000 chars (> MAX_TOOL_OUTPUT_CHARS=32,000 and >> old 4,000 cap)
    big_list = list(range(1500))  # >> old 200 list cap
    raw_contents = [
        types.Content(role="user", parts=[types.Part.from_text(text="Initial prompt " + ("P" * 20_000))]),
        types.Content(
            role="model",
            parts=[
                types.Part(text="Unsigned summary dropped", thought=True),
                types.Part(text="Signed thought kept", thought=True, thought_signature=b"sig-thought-1"),
                types.Part(
                    function_call=types.FunctionCall(
                        id="call_big_1",
                        name="read_file",
                        args={"path": "big.txt", "lines": big_list},
                    ),
                    thought_signature=b"sig-fc-big-1",
                ),
                types.Part(text="", thought_signature=b"sig-trailing-text"),
            ],
        ),
        types.Content(
            role="user",
            parts=[
                types.Part.from_function_response(
                    name="read_file",
                    response={"result": {"content": big_output}},
                    id="call_big_1",
                )
            ],
        ),
    ]
    serialized = engine._serialize_contents(raw_contents)
    assert "[truncated" not in json.dumps(serialized)
    assert len(serialized[1]["parts"]) == 3  # Unsigned thought dropped, 3 signed parts preserved!
    assert serialized[1]["parts"][0]["thought"] is True
    assert len(serialized[1]["parts"][1]["args"]["lines"]) == 1500

    rehydrated = engine._deserialize_contents(serialized)
    assert rehydrated is not None and len(rehydrated) == 3
    assert len(rehydrated[0].parts[0].text) == len("Initial prompt ") + 20_000
    assert rehydrated[1].parts[0].thought is True
    assert rehydrated[1].parts[0].thought_signature == b"sig-thought-1"
    assert rehydrated[1].parts[1].function_call.id == "call_big_1"
    assert rehydrated[1].parts[1].thought_signature == b"sig-fc-big-1"
    assert len(rehydrated[1].parts[1].function_call.args["lines"]) == 1500
    assert rehydrated[1].parts[2].text == ""
    assert rehydrated[1].parts[2].thought_signature == b"sig-trailing-text"
    assert rehydrated[2].parts[0].function_response.response["result"]["content"] == big_output

    # Boundary-safe trimming preserves turn 0, user/model alternation, and fc/fr pairs
    many_turns = [serialized[0]]
    for i in range(10):
        fc_t = {
            "role": "model",
            "parts": [{"type": "function_call", "name": "list_dir", "args": {"i": i}, "id": f"c_{i}"}],
        }
        fr_t = {
            "role": "user",
            "parts": [{"type": "function_response", "name": "list_dir", "response": {"result": {"ok": i}}, "id": f"c_{i}"}],
        }
        many_turns.extend([fc_t, fr_t])
    trimmed = engine._trim_serialized_turns_safely(many_turns, max_turns=7)
    assert len(trimmed) <= 7
    assert trimmed[0] == serialized[0]
    deser_trimmed = engine._deserialize_contents(trimmed)
    assert deser_trimmed is not None and len(deser_trimmed) == len(trimmed)

    # 2) End-to-end 3-segment run (initial + 2 resumes) verifies ZERO double-duplication of conversation_turns
    led = SpendLedger(tmp_path / "ledger.db")
    led.set_global_daily_limit(50.0)
    ckpt_dir = tmp_path / "ckpts"
    f_a = tmp_path / "a.txt"
    f_a.write_text("EXACT_FACT=314159\n", encoding="utf-8")

    class SegModels:
        def __init__(self, seg_idx: int, finish: bool = False):
            self.seg_idx = seg_idx
            self.finish = finish
            self.seen_contents: list[Any] = []

        def generate_content_stream(self, model, contents, config):
            self.seen_contents.append(list(contents))
            if _is_wrapup_config(config):
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text=f"Wrapup seg {self.seg_idx}.")]),
                            finish_reason=types.FinishReason.STOP,
                        )
                    ],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=800, candidates_token_count=20, thoughts_token_count=100, total_token_count=920
                    ),
                )
                return
            if self.finish:
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text="Final answer with EXACT_FACT=314159.")]),
                            finish_reason=types.FinishReason.STOP,
                        )
                    ],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=1200, cached_content_token_count=1000, candidates_token_count=25, thoughts_token_count=300, total_token_count=1525
                    ),
                )
                return
            cid = f"call_seg_{self.seg_idx}"
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(
                            role="model",
                            parts=[
                                types.Part(
                                    function_call=types.FunctionCall(id=cid, name="read_file", args={"path": str(f_a)}),
                                    thought_signature=f"sig-seg-{self.seg_idx}".encode("ascii"),
                                )
                            ],
                        ),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=900, candidates_token_count=20, thoughts_token_count=250, total_token_count=1170
                ),
            )

    m_s1 = SegModels(1)
    r_s1 = run_api_brain_task(
        task="Find EXACT_FACT in a.txt",
        workspace=str(tmp_path),
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=m_s1, close=lambda: None),
        checkpoints_dir=ckpt_dir,
    )
    assert r_s1["stop_reason"] == "safety_turn_fuse"
    tid = r_s1["resume_task_id"]
    c1 = json.loads((ckpt_dir / f"{tid}.json").read_text(encoding="utf-8"))
    assert len(c1["conversation_turns"]) == 4  # U0, M1(fc), U2(fr+wrap_notice), M3(wrapup)

    # Resume #1 -> pauses again at max_turns=1
    m_s2 = SegModels(2)
    r_s2 = run_api_brain_task(
        task="Continue step 2",
        resume_task_id=tid,
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=m_s2, close=lambda: None),
        checkpoints_dir=ckpt_dir,
    )
    assert r_s2["stop_reason"] == "safety_turn_fuse"
    assert r_s2["resume_mode"] == "structured_replay"
    assert r_s2["replayed_turns"] == 4
    assert (ckpt_dir / f"{tid}.seg1.json").exists()
    c2 = json.loads((ckpt_dir / f"{tid}.json").read_text(encoding="utf-8"))
    # No double-duplication: 4 prior turns + U4(resume_notice) + M5(fc) + U6(fr+wrap_notice) + M7(wrapup) = 8 turns (NOT 4 + 8 = 12!)
    assert len(c2["conversation_turns"]) == 8

    # Resume #2 -> finishes cleanly
    m_s3 = SegModels(3, finish=True)
    r_s3 = run_api_brain_task(
        task="Finish now",
        resume_task_id=tid,
        max_turns=3,
        ledger=led,
        client=SimpleNamespace(models=m_s3, close=lambda: None),
        checkpoints_dir=ckpt_dir,
    )
    assert r_s3["status"] == "ok"
    assert r_s3["resume_mode"] == "structured_replay"
    assert r_s3["replayed_turns"] == 8
    first_call_contents = m_s3.seen_contents[0]
    assert len(first_call_contents) == 9  # 8 replayed + 1 continuation user turn
    # Confirm exact thought_signature bytes survived across both resumes!
    fc_sigs = [
        p.thought_signature
        for t_obj in first_call_contents
        for p in (t_obj.parts or [])
        if getattr(p, "function_call", None) is not None
    ]
    assert fc_sigs == [b"sig-seg-1", b"sig-seg-2"]
    # Confirm initial user prompt appears ONCE (turn 0), never duplicated
    init_hits = sum(
        1
        for t_obj in first_call_contents
        for p in (t_obj.parts or [])
        if "Find EXACT_FACT in a.txt" in (getattr(p, "text", None) or "")
    )
    assert init_hits == 1


def test_v212_fix1_deserialize_validation_dangling_fc_binary_rehydration_400_fallback_and_digest_newest(
    tmp_path: Path, monkeypatch
):
    import base64
    import engine

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)

    # 1) Leading orphan function_response + trailing dangling model function_call stripped cleanly
    turns_with_orphans = [
        {"role": "user", "parts": [{"type": "function_response", "name": "list_dir", "response": {"result": {}}, "id": "old"}]},
        {"role": "model", "parts": [{"type": "text", "text": "orphan model"}]},
        {"role": "user", "parts": [{"type": "text", "text": "Clean anchor user turn"}]},
        {
            "role": "model",
            "parts": [
                {
                    "type": "function_call",
                    "name": "list_dir",
                    "args": {"path": "."},
                    "id": "c1",
                    "thought_signature_b64": base64.b64encode(b"sig1").decode("ascii"),
                }
            ],
        },
        {"role": "user", "parts": [{"type": "function_response", "name": "list_dir", "response": {"result": {"ok": True}}, "id": "c1"}]},
        {"role": "model", "parts": [{"type": "function_call", "name": "run_command", "args": {"command": "ls"}, "id": "dangling"}]},
    ]
    cleaned = engine._deserialize_contents(turns_with_orphans)
    assert cleaned is not None and len(cleaned) == 3
    assert [c.role for c in cleaned] == ["user", "model", "user"]
    assert cleaned[0].parts[0].text == "Clean anchor user turn"

    # Malformed mid-conversation parity mismatch or broken alternation returns None (safe digest fallback)
    bad_alternation = [
        {"role": "user", "parts": [{"type": "text", "text": "u1"}]},
        {"role": "user", "parts": [{"type": "text", "text": "u2"}]},
    ]
    assert engine._deserialize_contents(bad_alternation) is None

    bad_mid_parity = [
        {"role": "user", "parts": [{"type": "text", "text": "u1"}]},
        {"role": "model", "parts": [{"type": "function_call", "name": "list_dir", "args": {}, "id": "c1"}]},
        {"role": "user", "parts": [{"type": "text", "text": "missing function_response"}]},
        {"role": "model", "parts": [{"type": "text", "text": "m2"}]},
    ]
    assert engine._deserialize_contents(bad_mid_parity) is None

    # 2) binary_placeholder re-hydrates bytes when file exists, and emits crisp placeholder when missing
    png_file = tmp_path / "chart.png"
    png_bytes = b"\x89PNG\r\n\x1a\nfake_png_payload"
    png_file.write_bytes(png_bytes)
    new_txt = tmp_path / "extra.txt"
    new_txt.write_text("EXTRA_NEW_ATTACHMENT\n", encoding="utf-8")

    turns_bin = [
        {
            "role": "user",
            "parts": [
                {"type": "text", "text": "Inspect chart"},
                {"type": "binary_placeholder", "mime_type": "image/png", "bytes": len(png_bytes)},
            ],
        },
        {"role": "model", "parts": [{"type": "text", "text": "Partial chart analysis."}]},
    ]
    rehyd_ok = engine._deserialize_contents(turns_bin, attachment_paths=[str(png_file)])
    assert rehyd_ok is not None
    assert rehyd_ok[0].parts[1].inline_data.data == png_bytes
    assert rehyd_ok[0].parts[1].inline_data.mime_type == "image/png"

    rehyd_missing = engine._deserialize_contents(turns_bin, attachment_paths=[str(tmp_path / "gone.png")])
    assert rehyd_missing is not None
    assert f"[Previously attached binary: image/png, {len(png_bytes)} bytes]" in rehyd_missing[0].parts[1].text

    # Verify run_api_brain_task does NOT duplicate re-hydrated png at tail, while appending newly passed extra.txt!
    led = SpendLedger(tmp_path / "ledger.db")
    ckpt_dir = tmp_path / "ckpts"
    engine.save_checkpoint(
        ckpt_dir,
        {
            "version": 2,
            "task_id": "bin_resume_01",
            "task": "Inspect chart",
            "model_alias": "neon_xhigh",
            "mode": "full",
            "service_tier": "standard",
            "workspace": str(tmp_path),
            "attachment_paths": [str(png_file)],
            "turns_run": 1,
            "task_cost_usd": 0.05,
            "stop_reason": "cancelled",
            "summary": "Cancelled.",
            "tool_history": [],
            "conversation_turns": turns_bin,
        },
    )
    seen_bin_contents: list[Any] = []

    class BinResumeModels:
        def generate_content(self, model, contents, config):
            seen_bin_contents.extend(contents)
            return _mk_response(text="Chart + extra analyzed.", thoughts_tokens=300)

    r_bin = run_api_brain_task(
        task="Also check extra.txt",
        resume_task_id="bin_resume_01",
        attachment_paths=[str(png_file), str(new_txt)],
        ledger=led,
        client=SimpleNamespace(models=BinResumeModels()),
        checkpoints_dir=ckpt_dir,
    )
    assert r_bin["status"] == "ok"
    assert r_bin["resume_mode"] == "structured_replay"
    inline_count = sum(
        1 for t_obj in seen_bin_contents for p in (t_obj.parts or []) if getattr(p, "inline_data", None) is not None
    )
    assert inline_count == 1  # Re-hydrated in turn 0 only, not attached a second time!
    assert any("EXTRA_NEW_ATTACHMENT" in (getattr(p, "text", None) or "") for p in seen_bin_contents[-1].parts)

    # 3) Single-shot HTTP 400 / INVALID_ARGUMENT fallback on first resumed turn -> digest_fallback
    progress_evs: list[dict] = []
    seen_400_calls: list[list[Any]] = []

    class RejectReplay400Models:
        def generate_content(self, model, contents, config):
            seen_400_calls.append(list(contents))
            if len(seen_400_calls) == 1:
                raise RuntimeError("400 INVALID_ARGUMENT: Function call thought_signature expired or invalid.")
            return _mk_response(text="Succeeded cleanly via digest fallback!", thoughts_tokens=400)

    r_400 = run_api_brain_task(
        task="Finish after 400 fallback",
        resume_task_id="bin_resume_01",
        ledger=led,
        client=SimpleNamespace(models=RejectReplay400Models()),
        checkpoints_dir=ckpt_dir,
        progress_callback=progress_evs.append,
    )
    assert r_400["status"] == "ok"
    assert r_400["resume_mode"] == "digest_fallback"
    assert "replayed_turns" not in r_400
    assert len(seen_400_calls) == 2
    assert len(seen_400_calls[0]) == 3  # First attempt tried structured replay
    assert len(seen_400_calls[1]) == 1  # Fallback rebuilt single-turn compressed digest
    digest_prompt_txt = seen_400_calls[1][0].parts[0].text
    assert "NOTE: Resumed from a compressed text digest, not full verbatim prior turns." in digest_prompt_txt
    fb_evs = [e for e in progress_evs if e.get("phase") == "resume_replay_fallback"]
    assert len(fb_evs) == 1 and "400 INVALID_ARGUMENT" in fb_evs[0]["error"]

    # 4) _build_context_digest default max_chars == 120_000 and preserves newest turns when truncated
    assert engine.DEFAULT_DIGEST_MAX_CHARS == 120_000
    synth_turns = [
        {"role": "user" if i % 2 == 0 else "model", "parts": [{"type": "text", "text": f"TURN_MARKER_{i:02d}_" + ("x" * 180)}]}
        for i in range(1, 31)
    ]
    tight_digest = engine._build_context_digest(synth_turns, [], "Short summary", max_chars=1200)
    assert len(tight_digest) <= 1200
    assert "TURN_MARKER_30_" in tight_digest  # Newest turn preserved!
    assert "TURN_MARKER_01_" not in tight_digest  # Oldest turn omitted instead of chopping tail!


def test_v212_fix2_write_file_append_no_stream_fc_args_post_thought_idle_steering_and_aborted_attempts(
    tmp_path: Path, monkeypatch
):
    import engine
    import tools_local

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    assert engine.STANDARD_STREAM_IDLE_SEC == 300.0
    assert engine.FLEX_STREAM_IDLE_SEC == 120.0

    # 1) write_file append=False (default overwrite) + append=True + declaration + STATIC_SYSTEM_INSTRUCTION
    target = tmp_path / "nested" / "report.md"
    w1 = tools_local.execute_tool("write_file", {"path": str(target), "content": "Section 1\n"})
    assert w1["ok"] is True and w1["append"] is False
    assert w1["bytes"] == 10 and w1["total_bytes"] == 10
    assert target.read_text(encoding="utf-8") == "Section 1\n"

    w2 = tools_local.execute_tool("write_file", {"path": str(target), "content": "Section 2\n", "append": True})
    assert w2["ok"] is True and w2["append"] is True
    assert w2["bytes"] == 10 and w2["total_bytes"] == 20
    assert target.read_text(encoding="utf-8") == "Section 1\nSection 2\n"

    w3 = tools_local.execute_tool("write_file", {"path": str(target), "content": "Fresh\n", "append": False})
    assert w3["ok"] is True and w3["append"] is False and w3["total_bytes"] == 6
    assert target.read_text(encoding="utf-8") == "Fresh\n"

    full_decls = {d.name: d for d in engine.get_tools_for_mode("full")[0].function_declarations}
    wf_decl = full_decls["write_file"]
    assert "append" in wf_decl.parameters.properties
    assert "15-20 kb" in wf_decl.description.lower()
    assert "append=true" in engine.STATIC_SYSTEM_INSTRUCTION.lower()

    # 2) Verify stream_function_call_arguments is NEVER set in GenerateContentConfig (unsupported on Gemini Developer API mldev)
    seen_cfgs: list[Any] = []

    class InspectCfgModels:
        def generate_content(self, model, contents, config):
            seen_cfgs.append(config)
            if _is_wrapup_config(config):
                return _mk_response(text="Wrapup ok.", thoughts_tokens=100)
            return _mk_response(
                function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)})],
                thoughts_tokens=200,
            )

    led = SpendLedger(tmp_path / "ledger.db")
    run_api_brain_task(
        task="Check tool_config",
        workspace=str(tmp_path),
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=InspectCfgModels()),
        checkpoints_dir=tmp_path / "ckpts",
    )
    assert len(seen_cfgs) == 2  # allow_tools=True and allow_tools=False (wrapup)
    for cfg in seen_cfgs:
        tc = getattr(cfg, "tool_config", None)
        fcc = getattr(tc, "function_calling_config", None) if tc is not None else None
        assert getattr(fcc, "stream_function_call_arguments", None) is None

    # 3) Post-thought idle_timeout (thought_chars > 0, output_chars == 0) injects transient steering on attempt 2 ONLY
    #    without permanently mutating `contents` on Turn 2, and tracks `untracked_aborted_attempts`.
    evs_steered: list[dict] = []
    seen_attempt_texts: list[list[str]] = []

    class PostThoughtIdleStreamModels:
        def __init__(self):
            self.calls = 0

        def generate_content_stream(self, model, contents, config):
            self.calls += 1
            all_txts = [
                getattr(p, "text", "") or ""
                for t_obj in contents
                for p in (t_obj.parts or [])
                if getattr(p, "text", None)
            ]
            seen_attempt_texts.append(all_txts)
            if self.calls == 1:
                # Attempt 1 of Turn 1: emits thought chunks, zero visible output, then idle_timeout!
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(role="model", parts=[types.Part(text="Planning huge 60KB write_file...", thought=True)])
                        )
                    ]
                )
                raise TimeoutError("Stream idle_timeout after 300.0s (chunks=1)")
            if self.calls == 2:
                # Attempt 2 of Turn 1: sees transient steering notice -> splits into small write_file
                yield types.GenerateContentResponse(
                    candidates=[
                        types.Candidate(
                            content=types.Content(
                                role="model",
                                parts=[
                                    types.Part(
                                        function_call=types.FunctionCall(
                                            id="wf_1",
                                            name="write_file",
                                            args={"path": str(target), "content": "Chunked section\n", "append": False},
                                        ),
                                        thought_signature=b"sig-wf-1",
                                    )
                                ],
                            ),
                            finish_reason=types.FinishReason.STOP,
                        )
                    ],
                    usage_metadata=types.GenerateContentResponseUsageMetadata(
                        prompt_token_count=700, candidates_token_count=30, thoughts_token_count=200, total_token_count=930
                    ),
                )
                return
            # Turn 2: transient notice from Turn 1 Attempt 2 MUST NOT remain in permanent `contents`!
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[types.Part(text="Wrote file cleanly in chunks.")]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=800, candidates_token_count=20, thoughts_token_count=150, total_token_count=970
                ),
            )

    led_steer = SpendLedger(tmp_path / "ledger_steer.db")
    r_steer = run_api_brain_task(
        task="Write report",
        service_tier="standard",
        workspace=str(tmp_path),
        ledger=led_steer,
        client=SimpleNamespace(models=PostThoughtIdleStreamModels(), close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts_steer",
        progress_callback=evs_steered.append,
    )
    assert r_steer["status"] == "ok"
    assert r_steer["untracked_aborted_attempts"] == 1
    assert not any("timed out silently after thinking" in t for t in seen_attempt_texts[0])
    assert any("timed out silently after thinking" in t for t in seen_attempt_texts[1])  # Injected on attempt 2!
    assert not any("timed out silently after thinking" in t for t in seen_attempt_texts[2])  # NOT permanently in contents!
    retry_evs = [e for e in evs_steered if e.get("phase") == "retrying_api"]
    assert len(retry_evs) == 1
    assert retry_evs[0]["chunks_received"] == 1
    assert retry_evs[0]["thought_chars"] > 0
    # Ledger recorded ONLY the 2 completed turns (no bogus fabricated row for the aborted attempt)
    with led_steer._connect() as con:
        row_cnt = con.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0]
    assert row_cnt == 2

    # 4) Cold queue timeout with chunks_received == 0 must NOT inject post-thought steering notice
    seen_cold_texts: list[list[str]] = []

    class ColdTimeoutStreamModels:
        def __init__(self):
            self.calls = 0

        def generate_content_stream(self, model, contents, config):
            self.calls += 1
            seen_cold_texts.append(
                [getattr(p, "text", "") or "" for t_obj in contents for p in (t_obj.parts or []) if getattr(p, "text", None)]
            )
            if self.calls == 1:
                raise TimeoutError("Stream idle_timeout after 300.0s (chunks=0)")
            yield types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[types.Part(text="Recovered after cold queue.")]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ],
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=500, candidates_token_count=15, thoughts_token_count=150, total_token_count=665
                ),
            )

    r_cold = run_api_brain_task(
        task="Cold queue test",
        service_tier="standard",
        ledger=led_steer,
        client=SimpleNamespace(models=ColdTimeoutStreamModels(), close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts_steer",
    )
    assert r_cold["status"] == "ok"
    assert "untracked_aborted_attempts" not in r_cold  # 0 chunks received -> 0 partial streams lost
    assert not any("timed out silently after thinking" in t for call_txts in seen_cold_texts for t in call_txts)

    # 5) _api_error_response also includes untracked_aborted_attempts when > 0
    class AlwaysFailAfterChunkStream:
        def generate_content_stream(self, model, contents, config):
            yield types.GenerateContentResponse(
                candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="th", thought=True)]))]
            )
            raise TimeoutError("Stream idle_timeout after 300.0s (chunks=1)")

    r_fail = run_api_brain_task(
        task="Fail both attempts after chunks",
        service_tier="standard",
        ledger=led_steer,
        client=SimpleNamespace(models=AlwaysFailAfterChunkStream(), close=lambda: None),
        checkpoints_dir=tmp_path / "ckpts_steer",
    )
    assert r_fail["status"] == "api_error"
    assert r_fail["untracked_aborted_attempts"] == 2


def test_v212_fix3_recent_events_errors_job_archiving_resume_accounting_and_budget_semantics(
    tmp_path: Path, monkeypatch
):
    import threading
    import engine
    import server

    jobs_dir = tmp_path / "jobs"
    ckpts_dir = tmp_path / "ckpts"
    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("API_BRAIN_JOBS_DIR", str(jobs_dir))
    monkeypatch.setenv("API_BRAIN_CHECKPOINTS_DIR", str(ckpts_dir))

    jm = server.JobManager(jobs_dir=jobs_dir, checkpoints_dir=ckpts_dir)

    # 1) _on_progress preserves error & reason (truncated <=240 chars) in recent_events, sets & clears last_error
    step_ready = threading.Event()
    proceed_clear = threading.Event()
    finish_gate = threading.Event()
    cleared_checked = threading.Event()

    def progress_error_runner(**kwargs):
        cb = kwargs["progress_callback"]
        long_err = "503 UNAVAILABLE: " + ("E" * 300)
        cb({"phase": "retrying_api", "turn": 1, "active_service_tier": "flex", "error": long_err})
        cb({"phase": "upgrading_flex_to_standard", "turn": 1, "active_service_tier": "standard", "reason": "flex_transient_error: 503"})
        step_ready.set()
        proceed_clear.wait(timeout=5.0)
        cb({"phase": "api_responded", "turn": 1, "active_service_tier": "standard"})
        cleared_checked.set()
        finish_gate.wait(timeout=5.0)
        return {
            "status": "ok",
            "stop_reason": "completed",
            "task_id": kwargs["task_id_override"],
            "answer": "Done.",
            "footer": "[Usage | mock]",
        }

    s1 = jm.start_job(task="Progress error test", runner=progress_error_runner)
    jid1 = s1["job_id"]
    assert step_ready.wait(timeout=2.0)
    snap_err = jm.poll_job(jid1, wait_sec=0)
    assert "last_error" in snap_err and "flex_transient_error" in snap_err["last_error"]
    ev_by_phase = {e["phase"]: e for e in snap_err["recent_events"]}
    assert "503 UNAVAILABLE" in ev_by_phase["retrying_api"]["error"]
    assert len(ev_by_phase["retrying_api"]["error"]) <= 240
    assert ev_by_phase["upgrading_flex_to_standard"]["reason"] == "flex_transient_error: 503"

    proceed_clear.set()
    assert cleared_checked.wait(timeout=2.0)
    snap_cleared = jm.poll_job(jid1, wait_sec=0)
    assert "last_error" not in snap_cleared  # Cleared on api_responded!
    finish_gate.set()
    done1 = jm.poll_job(jid1, wait_sec=5)
    assert done1["status"] == "ok"

    # 2) Archiving prior jobs/<id>.json -> jobs/<id>.seg1.json, seg2.json on resume
    resumable_jid = "job_resume_arch"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    (jobs_dir / f"{resumable_jid}.json").write_text(
        json.dumps({"status": "cancelled", "stop_reason": "cancelled", "job_id": resumable_jid, "turns": 5}),
        encoding="utf-8",
    )

    def quick_runner_seg2(**kwargs):
        return {"status": "wall_timeout", "stop_reason": "wall_timeout", "task_id": kwargs["task_id_override"], "turns": 3}

    jm.start_job(task="", resume_task_id=resumable_jid, runner=quick_runner_seg2)
    res_seg2 = jm.poll_job(resumable_jid, wait_sec=5)
    assert res_seg2["status"] == "wall_timeout"
    seg1_path = jobs_dir / f"{resumable_jid}.seg1.json"
    assert seg1_path.exists()
    assert json.loads(seg1_path.read_text(encoding="utf-8"))["status"] == "cancelled"

    def quick_runner_seg3(**kwargs):
        return {"status": "ok", "stop_reason": "completed", "task_id": kwargs["task_id_override"], "turns": 2}

    jm.start_job(task="Finish", resume_task_id=resumable_jid, runner=quick_runner_seg3)
    res_seg3 = jm.poll_job(resumable_jid, wait_sec=5)
    assert res_seg3["status"] == "ok"
    seg2_path = jobs_dir / f"{resumable_jid}.seg2.json"
    assert seg2_path.exists()
    assert json.loads(seg2_path.read_text(encoding="utf-8"))["status"] == "wall_timeout"

    # 3) Per-task resume budget semantics + cumulative turns/tools/footer accounting
    led = SpendLedger(tmp_path / "ledger.db")
    led.set_global_daily_limit(100.0)
    sample = tmp_path / "s.txt"
    sample.write_text("ok\n", encoding="utf-8")

    # Case A: Cancelled at $1.83 -> resuming with default $10.00 enforces remaining $8.17 cumulative budget (NOT $11.83/$20.00!)
    engine.save_checkpoint(
        ckpts_dir,
        {
            "version": 2,
            "task_id": "ckpt_cancel_budget",
            "task": "Big research task",
            "model_alias": "carbon_high",
            "mode": "full",
            "service_tier": "standard",
            "workspace": str(tmp_path),
            "turns_run": 22,
            "tool_calls": 74,
            "task_cost_usd": 1.83,
            "stop_reason": "cancelled",
            "summary": "Cancelled after 22 turns.",
            "tool_history": [],
            "conversation_turns": [{"role": "user", "parts": [{"type": "text", "text": "Big research task"}]}],
        },
    )

    # Each Carbon Standard turn with 150k thoughts + 5k out costs ~$3.10 -> 3 turns = ~$9.30 >= $8.17 remaining!
    # (Whereas without cumulative remaining budget, $9.30 < $10.00 would run a 4th turn to ~$12.40 + $1.83 = $14.23!)
    class HeavyCarbonModels:
        def __init__(self):
            self.work_turns = 0

        def generate_content(self, model, contents, config):
            if _is_wrapup_config(config):
                return _mk_response(text="Budget cap reached cleanly at cumulative $10.", prompt_tokens=1000, thoughts_tokens=100, candidates_tokens=50)
            self.work_turns += 1
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(sample), "start_line": self.work_turns})],
                prompt_tokens=10_000,
                candidates_tokens=5_000,
                thoughts_tokens=150_000,
            )

    hm = HeavyCarbonModels()
    r_cum = run_api_brain_task(
        task="Continue research",
        resume_task_id="ckpt_cancel_budget",
        task_budget_usd=10.00,
        ledger=led,
        client=SimpleNamespace(models=hm),
        checkpoints_dir=ckpts_dir,
    )
    assert r_cum["stop_reason"] == "task_budget_reached"
    assert r_cum["budget_scope"] == "cumulative_remaining"
    assert abs(r_cum["effective_segment_budget_usd"] - 8.17) < 1e-4
    assert hm.work_turns == 3  # Stopped as soon as segment spend (~$9.42) crossed $8.17 remaining!
    assert r_cum["prior_turns_run"] == 22
    assert r_cum["turns"] == 4  # 3 work turns + 1 cheap wrap-up turn
    assert r_cum["cumulative_turns_run"] == 26
    assert r_cum["prior_tool_calls"] == 74
    assert r_cum["tool_calls"] == 3
    assert r_cum["cumulative_tool_calls"] == 77
    assert "total)" in r_cum["footer"]  # Footer explicitly shows ($X.XXX total) on resumed task!

    # Case B: Resuming a `task_budget_reached` checkpoint with task_budget_usd=0.80 after spending $1.30
    #         gives a fresh $0.80 segment budget (does NOT stop at 0 turns!)
    engine.save_checkpoint(
        ckpts_dir,
        {
            "version": 2,
            "task_id": "ckpt_budget_reached",
            "task": "Budget-paused task",
            "model_alias": "neon_xhigh",
            "mode": "full",
            "service_tier": "standard",
            "workspace": str(tmp_path),
            "turns_run": 5,
            "tool_calls": 10,
            "task_cost_usd": 1.30,
            "stop_reason": "task_budget_reached",
            "summary": "Hit budget.",
            "tool_history": [],
            "conversation_turns": [{"role": "user", "parts": [{"type": "text", "text": "Budget-paused task"}]}],
        },
    )

    class QuickFinishModels:
        def generate_content(self, model, contents, config):
            return _mk_response(text="Completed with incremental $0.80 budget!", prompt_tokens=1000, thoughts_tokens=500)

    r_seg = run_api_brain_task(
        task="Finish up",
        resume_task_id="ckpt_budget_reached",
        task_budget_usd=0.80,
        ledger=led,
        client=SimpleNamespace(models=QuickFinishModels()),
        checkpoints_dir=ckpts_dir,
    )
    assert r_seg["status"] == "ok"
    assert r_seg["turns"] == 1
    assert r_seg["budget_scope"] == "segment"
    assert abs(r_seg["effective_segment_budget_usd"] - 0.80) < 1e-6
    assert "total)" in r_seg["footer"]

    # Case C: Cancelled at $1.83, resumed with small incremental task_budget_usd=0.80 (< $1.83) -> treated as segment budget
    r_inc = run_api_brain_task(
        task="Small incremental pass",
        resume_task_id="ckpt_cancel_budget",  # Note: ckpt_cancel_budget is now task_budget_reached from r_cum; save a cancelled one
        task_budget_usd=0.80,
        ledger=led,
        client=SimpleNamespace(models=QuickFinishModels()),
        checkpoints_dir=ckpts_dir,
    )
    assert r_inc["status"] == "ok"
    assert r_inc["budget_scope"] == "segment"

    engine.save_checkpoint(
        ckpts_dir,
        {
            "version": 2,
            "task_id": "ckpt_cancel_small_inc",
            "task": "Cancelled at $1.83",
            "model_alias": "neon_xhigh",
            "mode": "full",
            "service_tier": "standard",
            "workspace": str(tmp_path),
            "turns_run": 8,
            "tool_calls": 12,
            "task_cost_usd": 1.83,
            "stop_reason": "cancelled",
            "summary": "Cancelled.",
            "tool_history": [],
            "conversation_turns": [{"role": "user", "parts": [{"type": "text", "text": "Cancelled at $1.83"}]}],
        },
    )
    r_inc2 = run_api_brain_task(
        task="Incremental $0.80 on cancelled",
        resume_task_id="ckpt_cancel_small_inc",
        task_budget_usd=0.80,
        ledger=led,
        client=SimpleNamespace(models=QuickFinishModels()),
        checkpoints_dir=ckpts_dir,
    )
    assert r_inc2["status"] == "ok"
    assert r_inc2["turns"] == 1
    assert r_inc2["budget_scope"] == "segment"
    assert abs(r_inc2["effective_segment_budget_usd"] - 0.80) < 1e-6


# ---------------------------------------------------------------------------
# v2.2.0 tests: max_output_tokens, disable_tools, concise, no LOW wrap-up demotion,
# >=10s X-Server-Timeout floor, and routine tool-turn Flex depth-drop immunity
# ---------------------------------------------------------------------------


def test_v220_max_output_tokens_disable_tools_and_concise_controls(tmp_path: Path):
    import engine
    import server

    led = SpendLedger(tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"

    # 1) Validation rejects invalid max_output_tokens upfront in both engine and JobManager
    for bad in (0, -50, 65537, True, "bad"):
        with pytest.raises(ValueError):
            run_api_brain_task(task="Hi", max_output_tokens=bad, ledger=led, client=SimpleNamespace(models=None))
        jm = server.JobManager(jobs_dir=tmp_path / "jobs", checkpoints_dir=ckpts)
        with pytest.raises(ValueError):
            jm.start_job(task="Hi", max_output_tokens=bad)

    # 2) disable_tools=True + concise=True + max_output_tokens=4096
    seen_cfgs = []

    class DirectModels:
        def generate_content(self, model, contents, config):
            seen_cfgs.append(config)
            return _mk_response(text="Crisp direct summary.", thoughts_tokens=900)

    res = run_api_brain_task(
        task="Summarize in 3 sentences.",
        model_alias="carbon_high",
        mode="verify",
        max_output_tokens=4096,
        disable_tools=True,
        concise=True,
        ledger=led,
        client=SimpleNamespace(models=DirectModels()),
        checkpoints_dir=ckpts,
    )
    assert res["status"] == "ok"
    assert res["max_output_tokens"] == 4096
    assert res["disable_tools"] is True
    assert res["concise"] is True
    assert len(seen_cfgs) == 1
    cfg = seen_cfgs[0]
    assert cfg.tools is None
    assert cfg.tool_config is None
    assert cfg.max_output_tokens == 4096
    assert "CONCISE OUTPUT CONTRACT (ACTIVE)" in cfg.system_instruction
    assert "Tools are disabled" in cfg.system_instruction
    assert "User-Constraint Precedence" in cfg.system_instruction

    # 3) All default mode system instructions include User-Constraint Precedence without concise appendix
    for m in ("full", "plan", "verify"):
        default_si = engine.get_system_instruction(m)
        assert "User-Constraint Precedence" in default_si
        assert "CONCISE OUTPUT CONTRACT (ACTIVE)" not in default_si
        concise_si = engine.get_system_instruction(m, concise=True)
        assert "CONCISE OUTPUT CONTRACT (ACTIVE)" in concise_si

    # 4) Async start_job forwards max_output_tokens, disable_tools, concise
    captured_async = {}

    def fake_runner(**kwargs):
        captured_async.update(kwargs)
        return {"status": "ok", "stop_reason": "completed", "answer": "Done", "footer": "[Usage | mock]"}

    jm = server.JobManager(jobs_dir=tmp_path / "jobs2", checkpoints_dir=ckpts)
    st = jm.start_job(
        task="Blind audit",
        model="carbon_high",
        mode="verify",
        service_tier="flex",
        max_output_tokens=8192,
        disable_tools=True,
        concise=True,
        runner=fake_runner,
    )
    polled = jm.poll_job(st["job_id"], wait_sec=5)
    assert polled["status"] == "ok"
    assert captured_async["max_output_tokens"] == 8192
    assert captured_async["disable_tools"] is True
    assert captured_async["concise"] is True


def test_v220_wrapup_preserves_thinking_level_and_caps_by_caller_max_output_tokens(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    f = tmp_path / "a.txt"
    f.write_text("abc", encoding="utf-8")

    cfgs = []

    class FuseModels:
        def generate_content(self, model, contents, config):
            cfgs.append(config)
            if _is_wrapup_config(config):
                return _mk_response(text="Full-depth wrap-up.", thoughts_tokens=1800)
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(f)})],
                thoughts_tokens=1500,
            )

    res = run_api_brain_task(
        task="Read file and finish",
        model_alias="neon_xhigh",
        workspace=str(tmp_path),
        max_turns=1,
        max_output_tokens=6000,
        concise=True,
        ledger=led,
        client=SimpleNamespace(models=FuseModels()),
        checkpoints_dir=ckpts,
    )
    assert res["stop_reason"] == "safety_turn_fuse"
    assert len(cfgs) == 2
    main_cfg, wrap_cfg = cfgs
    assert main_cfg.thinking_config.thinking_level == types.ThinkingLevel.XHIGH
    assert wrap_cfg.thinking_config.thinking_level == types.ThinkingLevel.XHIGH
    assert wrap_cfg.max_output_tokens == 6000  # Capped by caller's 6000 instead of 65536!
    assert wrap_cfg.tools == main_cfg.tools
    assert wrap_cfg.tool_config is None

    # Checkpoint preserves max_output_tokens & concise for resume
    saved = json.loads(Path(res["checkpoint_path"]).read_text(encoding="utf-8"))
    assert saved["max_output_tokens"] == 6000
    assert saved["concise"] is True
    assert saved["disable_tools"] is False


def test_v220_min_http_timeout_15s_and_never_sends_sub_10s_server_timeout_header(tmp_path: Path, monkeypatch):
    import engine

    assert engine.MIN_HTTP_TIMEOUT_SEC >= 15.0
    assert engine.MIN_SERVER_TIMEOUT_SEC >= 10

    led = SpendLedger(tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    f = tmp_path / "x.txt"
    f.write_text("data", encoding="utf-8")
    clock = {"t": 100.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["t"])

    headers_seen = []

    class SlowWallModels:
        def generate_content(self, model, contents, config):
            headers_seen.append(int(config.http_options.headers["X-Server-Timeout"]))
            if _is_wrapup_config(config):
                return _mk_response(text="Clean wall-timeout wrapup.", thoughts_tokens=400)
            # Turn 1 consumes 54s of a 60s wall cap -> only 6s left (<10s floor!)
            clock["t"] += 54.0
            return _mk_response(
                function_calls=[SimpleNamespace(name="read_file", args={"path": str(f)})],
                thoughts_tokens=1000,
            )

    res = run_api_brain_task(
        task="Inspect with 60s wall cap",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        max_wall_sec=60,
        ledger=led,
        client=SimpleNamespace(models=SlowWallModels()),
        checkpoints_dir=ckpts,
    )
    # Turn 2 must stop cleanly into wall_timeout instead of sending X-Server-Timeout: 6..8s (HTTP 400)!
    assert res["stop_reason"] == "wall_timeout"
    assert len(headers_seen) == 2  # Turn 1 + clean wrap-up
    assert all(h >= 10 for h in headers_seen)


def test_v220_routine_carbon_tool_turns_do_not_false_trigger_flex_depth_drop(tmp_path: Path):
    led = SpendLedger(tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    files = []
    for i in range(4):
        p = tmp_path / f"f{i}.txt"
        p.write_text(f"v{i}", encoding="utf-8")
        files.append(p)

    # Reproduces real Carbon telemetry from jobs 8f9569196ccb (peak=2879 -> 840 -> 850) & 83e3bdd0c08c (peak=430 -> 91 -> 65)
    for seq in ((2879, 840, 850, 12000), (430, 91, 65, 2500)):
        tiers = []

        class RoutineCarbonModels:
            def generate_content(self, model, contents, config):
                tiers.append(config.service_tier.value)
                idx = len(tiers) - 1
                if idx < 3:
                    return _mk_response(
                        function_calls=[SimpleNamespace(name="read_file", args={"path": str(files[idx])})],
                        thoughts_tokens=seq[idx],
                    )
                return _mk_response(text="Final thorough answer on Flex.", thoughts_tokens=seq[3])

        res = run_api_brain_task(
            task="Audit files on Flex",
            model_alias="carbon_high",
            service_tier="flex",
            workspace=str(tmp_path),
            ledger=led,
            client=SimpleNamespace(models=RoutineCarbonModels()),
            checkpoints_dir=ckpts,
        )
        assert res["status"] == "ok"
        assert tiers == ["flex", "flex", "flex", "flex"]
        assert res["flex_upgraded_to_standard"] is False
        assert res["flex_upgrade_reason"] == ""


def test_v220_mcp_tool_schemas_expose_new_parameters():
    import asyncio
    import server

    tools = asyncio.run(server.mcp.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(by_name.keys()) == set(server.LOADED_TOOLS)
    for tname in ("api_brain_run", "api_brain_start"):
        schema = getattr(by_name[tname], "input_schema", None) or getattr(by_name[tname], "inputSchema", {})
        props = schema.get("properties", {})
        assert "max_output_tokens" in props
        assert "disable_tools" in props
        assert "concise" in props


# ---------------------------------------------------------------------------
# v2.3.0 tests: max-intelligence fidelity, cache-preserving wrap-up, attachments, wall timeout
# ---------------------------------------------------------------------------


def test_v230_wrapup_preserves_none_tool_config_for_cache_and_falls_back_to_mode_none_if_model_calls_tool(tmp_path: Path):
    import engine
    from engine import run_api_brain_task
    from ledger import SpendLedger

    led = SpendLedger(db_path=tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")

    # Case 1: primary wrap-up answers cleanly with tool_config=None (single wrap-up call)
    cfgs1 = []

    class CleanWrapModels:
        def generate_content(self, *, model, contents, config):
            cfgs1.append(config)
            if len(cfgs1) == 1:
                return _mk_response(function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)}, id="fc1")])
            return _mk_response(text="Clean wrap-up answer.")

    res1 = run_api_brain_task(
        task="List dir",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=CleanWrapModels()),
        checkpoints_dir=ckpts,
    )
    assert res1["stop_reason"] == "safety_turn_fuse"
    assert len(cfgs1) == 2
    assert cfgs1[1].tool_config is None
    assert cfgs1[1].tools == cfgs1[0].tools
    assert cfgs1[1].max_output_tokens == 65536
    assert cfgs1[1].http_options.headers["X-Server-Timeout"] == str(int(engine.WRAPUP_SERVER_TIMEOUT_SEC))
    assert "Clean wrap-up answer." in res1["answer"]

    # Case 2: primary wrap-up ignores no-tools notice and emits a tool call with empty text -> retries once with Mode.NONE
    cfgs2 = []

    class StubbornWrapModels:
        def generate_content(self, *, model, contents, config):
            cfgs2.append(config)
            if len(cfgs2) == 1:
                return _mk_response(function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)}, id="fc1")])
            if len(cfgs2) == 2:
                return _mk_response(text="", function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)}, id="fc2")])
            return _mk_response(text="Fallback Mode.NONE wrap-up answer.")

    res2 = run_api_brain_task(
        task="List dir",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        max_turns=1,
        ledger=led,
        client=SimpleNamespace(models=StubbornWrapModels()),
        checkpoints_dir=ckpts,
    )
    assert res2["stop_reason"] == "safety_turn_fuse"
    assert len(cfgs2) == 3
    assert cfgs2[1].tool_config is None
    assert cfgs2[2].tool_config.function_calling_config.mode.value == "NONE"
    assert "Fallback Mode.NONE wrap-up answer." in res2["answer"]


def test_v230_max_output_tokens_thinking_starvation_auto_recovers_to_65536(tmp_path: Path):
    from engine import run_api_brain_task
    from ledger import SpendLedger

    led = SpendLedger(db_path=tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    progress_events = []
    seen_caps = []

    class StarvedThenOkModels:
        def generate_content(self, *, model, contents, config):
            seen_caps.append(config.max_output_tokens)
            if len(seen_caps) == 1:
                return _mk_response(
                    text="",
                    thoughts_tokens=2000,
                    candidates_tokens=0,
                    finish_reason="MAX_TOKENS",
                )
            return _mk_response(text="Full unstarved answer.", thoughts_tokens=3000, candidates_tokens=120, finish_reason="STOP")

    res = run_api_brain_task(
        task="Analyze deeply",
        model_alias="carbon_high",
        workspace=str(tmp_path),
        disable_tools=True,
        max_output_tokens=2048,
        ledger=led,
        client=SimpleNamespace(models=StarvedThenOkModels()),
        checkpoints_dir=ckpts,
        progress_callback=lambda ev: progress_events.append(ev),
    )
    assert res["status"] == "ok"
    assert seen_caps == [2048, 65536]
    assert res["max_output_tokens"] == 65536
    assert res["answer"] == "Full unstarved answer."
    assert any(ev.get("phase") == "max_tokens_starvation_recovery" for ev in progress_events)


def test_v230_text_attachments_400k_cap_and_explicit_truncation_banner(tmp_path: Path):
    import engine

    assert engine.MAX_TEXT_ATTACHMENT_CHARS == 400_000
    assert engine.MAX_TOTAL_TEXT_ATTACHMENTS_CHARS == 1_200_000

    p_mid = tmp_path / "mid.txt"
    p_mid.write_text("M" * 60_000, encoding="utf-8")
    parts_mid, _ = engine._load_attachment_parts([str(p_mid)], workspace=str(tmp_path))
    assert len(parts_mid) == 1
    assert "truncated" not in parts_mid[0].text
    assert parts_mid[0].text.count("M") == 60_000

    p_big = tmp_path / "big.txt"
    p_big.write_text("H" * 350_000 + "Z" * 150_000, encoding="utf-8")
    parts_big, _ = engine._load_attachment_parts([str(p_big)], workspace=str(tmp_path))
    txt_big = parts_big[0].text
    assert "truncated: showing first 300,000 + last 100,000 of 500,000 chars (100,000 chars omitted)" in txt_big
    assert "H" * 100 in txt_big
    assert "Z" * 100 in txt_big

    # Total budget cap across 4 x 400k files omits the 4th explicitly
    files = []
    for i in range(4):
        fp = tmp_path / f"f{i}.txt"
        fp.write_text(str(i) * 400_000, encoding="utf-8")
        files.append(str(fp))
    parts_tot, _ = engine._load_attachment_parts(files, workspace=str(tmp_path))
    assert len(parts_tot) == 4
    assert "omitted: total text attachment budget (1,200,000 chars) reached" in parts_tot[3].text


def test_v230_cua_subagent_uses_neon_xhigh_and_64k_tool_output_cap(tmp_path: Path, monkeypatch):
    import tools_local

    assert tools_local.MAX_TOOL_OUTPUT_CHARS == 64_000

    fake_agy = tmp_path / "fake_agy"
    fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(tools_local, "AGY_BIN", str(fake_agy))

    captured_cmd = []

    def fake_run(cmd, *, cwd, env, timeout_sec, cancel_event=None):
        captured_cmd.extend(cmd)
        return SimpleNamespace(returncode=0, stdout="OK", stderr="")

    monkeypatch.setattr(tools_local, "_run_subprocess_bounded", fake_run)
    out = tools_local.tool_cua_via_ultra("Click OK", workspace=str(tmp_path))
    assert out["exit_code"] == 0
    idx = captured_cmd.index("--model")
    assert captured_cmd[idx + 1] == "gemini-4-neon-xhigh"


def test_v230_wall_exhausted_skips_futile_retry_and_converts_mid_turn_timeout_to_clean_wall_timeout(tmp_path: Path, monkeypatch):
    import engine
    from engine import run_api_brain_task
    from ledger import SpendLedger

    monkeypatch.setattr(engine, "RETRY_BACKOFF_SEC", 0.0)
    led = SpendLedger(db_path=tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    (tmp_path / "f.txt").write_text("hello", encoding="utf-8")

    # Simulate wall clock starting at 0, turn 1 succeeds fast, turn 2 hits timeout after wall exhausted (t=65 > 60)
    clock = {"now": 0.0}
    monkeypatch.setattr(engine.time, "monotonic", lambda: clock["now"])

    calls = []

    class TimeoutAfterTurn1Models:
        def generate_content(self, *, model, contents, config):
            calls.append(config)
            if len(calls) == 1:
                clock["now"] = 5.0
                return _mk_response(function_calls=[SimpleNamespace(name="list_dir", args={"path": str(tmp_path)}, id="fc1")])
            if len(calls) == 2:
                clock["now"] = 65.0  # Exceeds max_wall_sec=60
                raise TimeoutError("Read timed out after wall clock exhausted")
            return _mk_response(text="Clean wall-timeout wrap-up summary.")

    res = run_api_brain_task(
        task="Timeout mid-task",
        model_alias="carbon_high",
        service_tier="flex",
        workspace=str(tmp_path),
        max_wall_sec=60,
        ledger=led,
        client=SimpleNamespace(models=TimeoutAfterTurn1Models()),
        checkpoints_dir=ckpts,
    )
    assert res["stop_reason"] == "wall_timeout"
    assert res["status"] == "wall_timeout"
    # Exactly 3 calls: turn 1 OK, turn 2 timeout (NO futile retry & NO Flex->Std retry), turn 3 clean wrap-up
    assert len(calls) == 3
    assert "Clean wall-timeout wrap-up summary." in res["answer"]
    assert res.get("resume_task_id") == res["task_id"]


# ---------------------------------------------------------------------------
# v2.4.0 tests: "Full Stays Full" Workspace plugin shims, local MCP bridge, native generate_image
# ---------------------------------------------------------------------------


def test_v240_non_recursive_workspace_plugin_cli_shims_first_on_path(tmp_path: Path, monkeypatch):
    import tools_local

    fake_ls = tmp_path / "fake_language_server"
    fake_ls.write_text(
        "#!/bin/sh\n"
        "# Verify PATH handed to language_server points to real plugin dir and NOT shim dir\n"
        "echo \"LS_ARGS=$* REAL_WHICH=$(which $2)\"\n",
        encoding="utf-8",
    )
    fake_ls.chmod(0o755)

    pbin_root = tmp_path / "plugin_bin"
    for name in ("gslides", "gdrive"):
        d = pbin_root / name
        d.mkdir(parents=True)
        exe = d / name
        exe.write_text("#!/bin/sh\necho REAL_BIN\n", encoding="utf-8")
        exe.chmod(0o755)

    shim_dir = tmp_path / "shims"
    monkeypatch.setenv("API_BRAIN_LANGUAGE_SERVER_BIN", str(fake_ls))
    monkeypatch.setenv("API_BRAIN_PLUGIN_BIN_ROOT", str(pbin_root))
    monkeypatch.setenv("API_BRAIN_PLUGIN_SHIMS_DIR", str(shim_dir))
    monkeypatch.setenv("ANTIGRAVITY_PLUGIN_SHIM_DIR", "/var/folders/dead/agy-plugin-cli-stale")

    res = tools_local.tool_run_command("AGY_ACCOUNT=work@example.com gslides readonly info deck123", cwd=str(tmp_path))
    assert res["exit_code"] == 0, res
    assert "LS_ARGS=plugin-cli gslides readonly info deck123" in res["stdout"]
    assert f"REAL_WHICH={pbin_root / 'gslides' / 'gslides'}" in res["stdout"]


def test_v240_mcp_server_call_bridge_and_recursive_block(tmp_path: Path, monkeypatch):
    import sys
    import tools_local

    fake_mcp_py = tmp_path / "fake_orcaslicer_mcp.py"
    fake_mcp_py.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    mid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    if m == 'initialize':\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'protocolVersion':'2024-11-05','capabilities':{}}})+'\\n')\n"
        "        sys.stdout.flush()\n"
        "    elif m == 'tools/list':\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'tools':[{'name':'slice_plate','description':'Slice 3MF','inputSchema':{'type':'object'}}]}})+'\\n')\n"
        "        sys.stdout.flush()\n"
        "    elif m == 'tools/call':\n"
        "        p = msg.get('params') or {}\n"
        "        sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':mid,'result':{'content':[{'type':'text','text':'sliced:'+p.get('name')+':'+str((p.get('arguments') or {}).get('plate'))}]}})+'\\n')\n"
        "        sys.stdout.flush()\n",
        encoding="utf-8",
    )
    cfg_file = tmp_path / "mcp_config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "api-brain": {"command": sys.executable, "args": ["server.py"]},
                    "orcaslicer": {"command": sys.executable, "args": [str(fake_mcp_py)]},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("API_BRAIN_MCP_CONFIG_PATH", str(cfg_file))

    blocked = tools_local.tool_mcp_server_call("api-brain", action="list_tools")
    assert "forbidden" in blocked["error"].lower()

    listed = tools_local.tool_mcp_server_call("orcaslicer", action="list_tools")
    assert listed["tool_count"] == 1
    assert listed["tools"][0]["name"] == "slice_plate"

    called = tools_local.tool_mcp_server_call("orcaslicer", action="call_tool", tool="slice_plate", args_json='{"plate": 2}')
    assert called["is_error"] is False
    assert "sliced:slice_plate:2" in called["result"]


def test_v240_full_mode_exposes_native_tools_and_generate_image_logs_spend(tmp_path: Path):
    import engine
    from engine import run_api_brain_task
    from ledger import SpendLedger

    decls_full = {d.name for d in engine.get_tools_for_mode("full")[0].function_declarations}
    assert {"mcp_server_call", "generate_image", "run_command", "delegate_cua_to_ultra", "cua_driver_call"}.issubset(decls_full)

    led = SpendLedger(db_path=tmp_path / "ledger.db")
    ckpts = tmp_path / "ckpts"
    calls = []
    png_magic = b"\x89PNG\r\n\x1a\nFAKEIMAGEBYTES"

    class ImageCapableModels:
        def generate_content(self, *, model, contents, config):
            calls.append((model, config))
            if model == "gemini-3-pro-image":
                img_part = SimpleNamespace(
                    inline_data=SimpleNamespace(data=png_magic, mime_type="image/png"),
                    text=None,
                    thought=False,
                    function_call=None,
                )
                txt_part = SimpleNamespace(inline_data=None, text="Rendered clean slide graphic.", thought=False, function_call=None)
                cand = SimpleNamespace(content=SimpleNamespace(role="model", parts=[txt_part, img_part]), finish_reason="STOP")
                return SimpleNamespace(
                    candidates=[cand],
                    function_calls=[],
                    text="Rendered clean slide graphic.",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=200,
                        cached_content_token_count=0,
                        candidates_token_count=1290,
                        thoughts_token_count=0,
                        total_token_count=1490,
                    ),
                )
            if len(calls) == 1:
                return _mk_response(
                    function_calls=[
                        SimpleNamespace(
                            name="generate_image",
                            args={"prompt": "Isometric dark-factory cell", "output_path": "renders/cell.png", "aspect_ratio": "16:9"},
                            id="fc_img1",
                        )
                    ]
                )
            return _mk_response(text="Image generated and verified.")

    res = run_api_brain_task(
        task="Generate hero graphic",
        model_alias="neon_xhigh",
        mode="full",
        workspace=str(tmp_path),
        ledger=led,
        client=SimpleNamespace(models=ImageCapableModels()),
        checkpoints_dir=ckpts,
    )
    assert res["status"] == "ok"
    out_img = tmp_path / "renders" / "cell.png"
    assert out_img.is_file()
    assert out_img.read_bytes() == png_magic
    assert res["task_cost_usd"] >= 0.15  # Includes gemini-3-pro-image call cost!
    assert led.get_spent_today() >= 0.15


def test_v240_cli_entrypoint_and_version_sync(tmp_path: Path, monkeypatch, capsys):
    import tomllib
    import ledger
    import server

    monkeypatch.setenv("API_BRAIN_DB_PATH", str(tmp_path / "ledger.db"))
    assert server.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "2.4.0"

    assert server.main(["--help"]) == 0
    help_out = capsys.readouterr().out
    assert "autobot-api-brain-mcp 2.4.0" in help_out

    assert server.main(["--status"]) == 0
    status_data = json.loads(capsys.readouterr().out)
    assert status_data["server_version"] == "2.4.0"

    # Repo-export version alignment (when running inside checkout)
    pkg_dir = Path(__file__).resolve().parent
    pp = pkg_dir / "pyproject.toml"
    if pp.exists():
        meta = tomllib.loads(pp.read_text(encoding="utf-8"))
        assert meta["project"]["version"] == server.SERVER_VERSION
    repo_root = pkg_dir.parent.parent
    ver_file = repo_root / "VERSION"
    if ver_file.exists():
        assert ver_file.read_text(encoding="utf-8").strip() == server.SERVER_VERSION
    srv_json = repo_root / "server.json"
    if srv_json.exists():
        sj = json.loads(srv_json.read_text(encoding="utf-8"))
        assert sj["version"] == server.SERVER_VERSION

    # Wheel/site-packages state dir resolves to XDG_DATA_HOME instead of site-packages
    fake_site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    fake_site.mkdir(parents=True)
    monkeypatch.setattr(ledger, "__file__", str(fake_site / "ledger.py"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert ledger.default_state_dir() == tmp_path / "xdg" / "autobot-api-brain"


def test_v240_cross_os_shell_resolver(tmp_path: Path, monkeypatch):
    import tools_local

    missing_zsh = tmp_path / "no_bin_zsh"
    monkeypatch.setattr(
        tools_local.shutil,
        "which",
        lambda name: "/usr/bin/bash" if name == "bash" else None,
    )
    assert tools_local._resolve_shell_command("echo hi", zsh_path=missing_zsh) == [
        "/usr/bin/bash",
        "-lc",
        "echo hi",
    ]

    monkeypatch.setattr(tools_local.shutil, "which", lambda name: None)
    assert tools_local._resolve_shell_command("echo hi", zsh_path=missing_zsh) == [
        "/bin/sh",
        "-c",
        "echo hi",
    ]

    monkeypatch.setattr(tools_local.os, "name", "nt")
    monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
    assert tools_local._resolve_shell_command("echo hi", zsh_path=missing_zsh) == [
        r"C:\Windows\System32\cmd.exe",
        "/d",
        "/s",
        "/c",
        "echo hi",
    ]









