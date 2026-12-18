"""Targeted regression tests for code-review security and correctness fixes."""

import csv
import io
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

import conftest                                            # noqa: F401
import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import ablations
import anti_gaming
import brains
import config as C
import costs
import events
import export_dataset
import joint_mode
import ratings
import recorder
import runtime
import server
import storage_supabase
from storage import LocalStorage


def test_obs_error_sanitizes_and_safe_err_word_boundary():
    runtime._obs_error(
        RuntimeError("boom at https://secret.example?api_key=sk-abcdefghijklmnopqrst /etc/passwd"),
        where="unit",
    )
    with runtime.OBS_LOCK:
        msg = runtime.OBS["last_error"]
    assert "sk-abcdefghijklmnopqrst" not in msg
    assert "https://secret.example" not in msg
    assert "/etc/passwd" not in msg
    assert "rate limited" not in runtime._safe_err("failed to generate output").lower()
    assert "rate limited" not in runtime._safe_err("separate concern failed").lower()
    assert "429" in runtime._safe_err("upstream rate limit exceeded")
    assert "429" in runtime._safe_err("HTTP 429 too many requests")


def test_debug_endpoints_and_openrouter_ping_doc():
    client = TestClient(server.app)
    assert client.get("/api/debug/cooldowns").status_code == 403
    assert client.get("/api/debug/openrouter_ping").status_code == 403
    assert server.debug_openrouter_ping.__doc__ is not None
    import inspect
    default_model = inspect.signature(server.debug_openrouter_ping).parameters["model"].default
    assert default_model in C.ARENA_MODELS


def test_recorder_save_html_escapes_script_breakout(tmp_path):
    rec = recorder.ReplayRecorder()
    rec.thoughts = [{"f": 0, "turn": 1, "a": "</script><script>alert(1)</script>\u2028", "b": "\u2029"}]
    rec.frames = [[100, 100, 1, 0]]
    rec.build = lambda: {
        "v": 2,
        "meta": {"width": 1280, "height": 720, "floor_y": 64, "fps": 30,
                 "weapon": "sword", "sharp": ["tip"],
                 "p1": {"name": "A", "color": "#56dc82", "dark": "#287842", "facing": 1},
                 "p2": {"name": "B", "color": "#5aa0ff", "dark": "#2a508c", "facing": -1}},
        "frames": rec.frames,
        "events": [],
        "thoughts": rec.thoughts,
    }
    out = tmp_path / "replay.html"
    rec.save_html(str(out))
    html = out.read_text(encoding="utf-8")
    assert "</script><script>alert(1)</script>" not in html
    assert "\\u003c/script>" in html
    assert "\\u2028" in html and "\\u2029" in html


def test_postgrest_quote_escapes_and_rejects_control_chars():
    assert storage_supabase._postgrest_quote('a),b.eq."x\\y') == '"a),b.eq.\\"x\\\\y"'
    with pytest.raises(ValueError):
        storage_supabase._postgrest_quote("bad\nmodel")
    st = storage_supabase.SupabaseStorage(url="https://database.invalid", key="test")
    st.http.close()
    captured = {}
    def handler(req):
        captured["or"] = req.url.params.get("or")
        return httpx.Response(200, json=[])
    st.http = httpx.Client(transport=httpx.MockTransport(handler))
    st.head_to_head("a,b", "c(d)")
    st.http.close()
    assert captured["or"] == '(and(model_a.eq."a,b",model_b.eq."c(d)"),and(model_a.eq."c(d)",model_b.eq."a,b"))'


def test_csv_export_neutralizes_formulas_but_keeps_numbers():
    out = export_dataset.to_csv("matches", [
        {"match_id": "=cmd|'/C calc'!A0", "model_a": "+SUM(1,2)", "model_b": "@evil",
         "turns": -3, "created": 1.0}
    ])
    rows = list(csv.DictReader(io.StringIO(out)))
    assert rows[0]["match_id"].startswith("'=cmd")
    assert rows[0]["model_a"].startswith("'+SUM")
    assert rows[0]["model_b"].startswith("'@evil")
    assert rows[0]["turns"] == "-3"


def test_server_csv_export_neutralizes_formulas(monkeypatch):
    client = TestClient(server.app)
    fake_rows = [{
        "id": "abc123", "created": time.time(), "model_a": "=1+1", "model_b": "mock:duelist",
        "blind": 0, "voted": 1, "status": "done", "votes": [],
    }]
    monkeypatch.setattr(server.store, "export_matches", lambda **kw: [dict(fake_rows[0])])
    r = client.get("/api/export?fmt=csv&limit=5")
    assert r.status_code == 200
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert rows[0]["model_a"] == "'=1+1"


def test_flail_offsets_in_recorder_and_anti_gaming():
    assert len(recorder.FLAIL_EXTRA) == 4
    rec = recorder.ReplayRecorder()
    f1_bodies = [[100.0, 200.0, 0.0]] + [[110.0 + i, 200.0, 0.0] for i in range(14)]
    f2_bodies = [[500.0, 200.0, 0.0]] + [[510.0 + i, 200.0, 0.0] for i in range(14)]
    flat = [100.0, 100.0, 1, 0]
    for b in f1_bodies + f2_bodies:
        flat.extend(b)
    rec.frames = [flat]
    class _F:
        def __init__(self, name):
            self.name = name
    rec.match = types.SimpleNamespace(
        weapon="flail", log=[], f1=_F("Fighter A"), f2=_F("Fighter B")
    )
    metrics = rec._proxy_metrics()
    assert metrics["avg_distance"] == 400.0

    # anti_gaming reads fighter B's torso x (500.0), not fighter A's flail link
    assert anti_gaming._frames_fighter_x([flat], 0, weapon="flail") == [100.0]
    assert anti_gaming._frames_fighter_x([flat], 1, weapon="flail") == [500.0]


def test_events_flail_cup_matches_withdrawn_status():
    flail = next(e for e in events.EVENTS if e["id"] == "weapon-cup-flail")
    combined = f"{flail.get('blurb', '')} {flail.get('caveat', '')}".lower()
    assert "0.19" not in combined
    assert "asymmetric by configuration" not in combined
    assert "withdrawn" in combined


def test_local_storage_finish_does_not_overwrite_cancelled_match(tmp_path):
    st = LocalStorage(root=str(tmp_path))
    mid = st.create_match("mock:duelist", "mock:berserker", ["tip"], blind=True)
    assert st.cancel_match(mid) is True
    assert st.is_cancelled(mid) is True
    assert st.finish_match(mid, "a", "kill", 3, {"meta": {}, "frames": []}) is False
    assert st.get_match(mid)["status"] == "error"
    # leaderboard accepts public_only for contract parity
    assert isinstance(st.leaderboard(public_only=True), list)


def test_supabase_leaderboard_omits_nonexistent_columns_and_counts_exact():
    st = storage_supabase.SupabaseStorage(url="https://database.invalid", key="test")
    st.http.close()
    seen = []
    def handler(req):
        seen.append(req)
        if req.url.path.endswith("/elo"):
            assert "or" not in req.url.params
            return httpx.Response(200, json=[])
        if req.headers.get("prefer") == "count=exact":
            return httpx.Response(200, headers={"Content-Range": "0-0/7"}, json=[{"id": "1"}])
        return httpx.Response(500, json={"error": "boom"})
    st.http = httpx.Client(transport=httpx.MockTransport(handler))
    assert st.leaderboard(public_only=True) == []
    stats = st.vote_rate_stats(window_days=7)
    assert stats["window"]["done"] == 7 and stats["lifetime"]["voted"] == 7
    st.http.close()

    # vote_rate_stats raises on HTTP error instead of returning 0
    st2 = storage_supabase.SupabaseStorage(url="https://database.invalid", key="test")
    st2.http.close()
    st2.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(httpx.HTTPStatusError):
        st2.vote_rate_stats()
    st2.http.close()


def test_groq_cooldown_prefix_and_usage_recording(monkeypatch):
    b = brains.GroqBrain.__new__(brains.GroqBrain)
    brains.Brain.__init__(b, ["tip"], "macro", "sword")
    b.model = "llama-3.3-70b-versatile"
    b.label = "groq-test"
    b._byok = False
    b._inflight = 0
    calls = []
    class _Resp:
        status_code = 200
        def json(self):
            return {
                "choices": [{"message": {"content": '{"thought":"go","action":"thrust","footwork":"advance"}'},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 111, "completion_tokens": 22},
            }
    class _Client:
        headers = {}
        def post(self, url, json=None):
            calls.append(url)
            return _Resp()
    b._client = _Client()
    b.decide({"turn": 1})
    assert b.usage_snapshot() == {"prompt_tokens": 111, "completion_tokens": 22, "calls": 1}
    b.chat("sys", "user")
    assert b.usage_snapshot()["calls"] == 2

    # Cooldown under "groq:<model>" prevents calling self during decide_with_timeout
    calls.clear()
    monkeypatch.setattr(brains, "_COOLDOWN", {"groq:llama-3.3-70b-versatile": time.time() + 30})
    monkeypatch.setattr(brains, "_buddies_for", lambda *a, **k: [])
    res = b.decide_with_timeout({"turn": 1, "my_hp": 100, "enemy_hp": 100, "distance": 150})
    # When everything is cooling down, only ONE fallback attempt fires (not 2 retries)
    assert len(calls) == 1
    assert res["action"] in brains.ACTIONS


def test_gemini_usage_metadata_object_parsing():
    b = brains.GeminiBrain.__new__(brains.GeminiBrain)
    brains.Brain.__init__(b, ["tip"], "macro", "sword")
    b.model = "gemini-test"
    b.label = "gem"
    b.convo = []
    um = types.SimpleNamespace(prompt_token_count=77, candidates_token_count=19)
    fake_resp = types.SimpleNamespace(
        usage_metadata=um,
        text='{"thought":"hi","action":"thrust","footwork":"hold"}',
    )
    b.client = types.SimpleNamespace(
        models=types.SimpleNamespace(generate_content=lambda **kw: fake_resp)
    )
    fake_types = types.SimpleNamespace(GenerateContentConfig=lambda **kw: kw, Schema=lambda **kw: kw)
    fake_genai = types.SimpleNamespace(types=fake_types)
    sys.modules.setdefault("google", types.ModuleType("google"))
    old = sys.modules.get("google.genai")
    sys.modules["google.genai"] = fake_genai
    try:
        b.decide({"turn": 1})
        b.chat("sys", "usr")
    finally:
        if old is None:
            sys.modules.pop("google.genai", None)
        else:
            sys.modules["google.genai"] = old
    assert b.usage_snapshot() == {"prompt_tokens": 154, "completion_tokens": 38, "calls": 2}


def test_costs_rollup_per_side_tokens_and_30d_budget(monkeypatch):
    now = time.time()
    rows = [
        {
            "created": now - 60,
            "prompt_tokens_a": 1_000_001, "completion_tokens_a": 100,
            "prompt_tokens_b": 10, "completion_tokens_b": 5,
            "api_calls_a": 2, "api_calls_b": 1,
            "model_used_a": "openai/gpt-4o-mini",
            "model_used_b": "deepseek/chat",
        },
        {
            "created": now - 10 * 86400,
            "prompt_tokens_a": 1_000_000, "completion_tokens_a": 0,
            "prompt_tokens_b": 0, "completion_tokens_b": 0,
            "api_calls_a": 1, "api_calls_b": 0,
            "model_used_a": "openai/gpt-4o-mini",
            "model_used_b": "openai/gpt-4o-mini",
        },
    ]
    out = costs.rollup(rows, days=30, now=now)
    assert out["by_model"]["openai/gpt-4o-mini"]["prompt_tokens"] == 2_000_001
    assert out["by_model"]["deepseek/chat"]["prompt_tokens"] == 10

    monkeypatch.setenv("BUDGET_MONTHLY_USD", "0.20")
    monkeypatch.setattr(
        server.store, "export_matches",
        lambda since=None, **kw: [r for r in rows if r["created"] >= (since or 0)],
    )
    resp = TestClient(server.app).get("/api/costs?days=1").json()
    assert resp["window"]["matches"] == 1
    assert resp["budget"]["monthly"]["spent_usd"] > 0.20
    assert resp["budget"]["monthly"]["status"] == "over"


def test_joint_mode_weapon_blocks_and_invalid_counters():
    dagger_p = joint_mode.build_joint_system_prompt(["tip"], weapon="dagger")
    spear_p = joint_mode.build_joint_system_prompt(["tip"], weapon="spear")
    assert "DAGGER" in dagger_p and "SWORD" not in dagger_p
    assert "SPEAR" in spear_p and "SWORD" not in spear_p
    bad = joint_mode.sanitize_joint_reply({
        "thought": "x", "joints": {"shoulder": "explode"}, "footwork": "moonwalk", "fire": "yes"
    })
    assert bad["joints"]["shoulder"] == "hold"
    assert bad["footwork"] == "hold"
    assert bad["fire"] is True
    assert bad["_invalid_action"]
    assert bad["_invalid_footwork"] == "moonwalk"


def test_normalized_coords_no_raw_pixels():
    s = {
        "distance": 180,
        "enemy_sword_tip_distance_to_me": 55,
        "me": {"torso": [520, 150], "head": [520, 190], "velocity": [64, -36]},
        "enemy": {"torso": [700, 152], "head": [700, 192], "velocity": [-128, 72]},
        "relative": {"dx": 180, "dy": 2, "head_dx": 180, "head_dy": 4, "head_to_head_distance": 180},
        "ranged_hint": {"space_ahead_px": 640, "space_behind_px": 320, "closing_speed_px_s": 128,
                        "vertical_drop_to_compensate": 36, "aim_at_enemy_head": [700, 192],
                        "per_shot": {"draw_shot": {"vertical_drop_to_compensate": 36}}},
    }
    n = ablations.normalized_coords(s)
    assert n["distance"] == round(180 / 1280, 4)
    assert n["enemy_sword_tip_distance_to_me"] == round(55 / 1280, 4)
    assert n["relative"]["dx"] == round(180 / 1280, 4)
    assert n["relative"]["dy"] == round(2 / 720, 4)
    assert n["me"]["velocity"] == [round(64 / 1280, 4), round(-36 / 720, 4)]
    assert n["ranged_hint"]["space_ahead_px"] == 0.5
    assert n["ranged_hint"]["space_behind_px"] == 0.25
    assert n["ranged_hint"]["vertical_drop_to_compensate"] == round(36 / 720, 4)


def test_ratings_fit_with_ci_excludes_nu_sentinel():
    pairs = [("A", "B", 1.0), ("B", "C", 1.0), ("A", "C", 0.5)]
    rows = ratings.fit_with_ci(pairs, bootstraps=10, min_matches=0)
    assert all(r["model"] != "_nu" for r in rows)


def test_extract_json_handles_trailing_braces_and_buddies_respect_keys(monkeypatch):
    parsed = brains._extract_json('{"thought":"go","action":"thrust","footwork":"hold"} note {not json}')
    assert parsed["action"] == "thrust"
    monkeypatch.setattr(C, "OPENROUTER_API_KEY", "test-or")
    monkeypatch.setattr(C, "GROQ_API_KEY", "")
    b = types.SimpleNamespace(model="google/gemma-4-31b-it:free")
    buddies = brains._buddies_for(b, k=10)
    assert all(not m.startswith("groq:") for m in buddies)


def test_groq_buddies_for_handles_unslashed_and_slashed_ids(monkeypatch):
    monkeypatch.setattr(C, "OPENROUTER_API_KEY", "test-or")
    monkeypatch.setattr(C, "GROQ_API_KEY", "test-groq")
    monkeypatch.setattr(brains, "_COOLDOWN", {})

    unslashed = brains.GroqBrain.__new__(brains.GroqBrain)
    unslashed.model = "llama-3.3-70b-versatile"
    buddies_u = brains._buddies_for(unslashed, k=10)
    assert buddies_u
    assert "groq:llama-3.3-70b-versatile" not in buddies_u

    slashed = brains.GroqBrain.__new__(brains.GroqBrain)
    slashed.model = "openai/gpt-oss-120b"
    buddies_s = brains._buddies_for(slashed, k=10)
    assert buddies_s
    assert "groq:openai/gpt-oss-120b" not in buddies_s
    assert "openai/gpt-oss-120b" not in buddies_s


def test_supabase_is_cancelled_select_and_finish_allows_null_cancelled():
    st = storage_supabase.SupabaseStorage(url="https://database.invalid", key="test")
    st.http.close()
    seen = []
    rows_by_id = {
        "m-null": {"id": "m-null", "cancelled": None, "status": "running"},
        "m-cancel": {"id": "m-cancel", "cancelled": True, "status": "error"},
    }

    def handler(req):
        seen.append(req)
        mid = req.url.params.get("id", "")[3:]
        row = rows_by_id.get(mid)
        if req.method == "GET":
            assert req.url.params.get("select") == "cancelled"
            return httpx.Response(200, json=[{"cancelled": row["cancelled"]}] if row else [])
        if req.method == "PATCH":
            assert req.url.params.get("or") == "(cancelled.eq.false,cancelled.is.null)"
            if not row or row["cancelled"] is True:
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{**row, "status": "done"}])
        return httpx.Response(200, json={})

    st.http = httpx.Client(transport=httpx.MockTransport(handler))
    assert st.is_cancelled("m-null") is False
    assert st.is_cancelled("m-cancel") is True
    assert st.finish_match("m-null", "a", "kill", 2, {"meta": {}, "frames": []}) is True
    assert st.finish_match("m-cancel", "a", "kill", 2, {"meta": {}, "frames": []}) is False
    st.http.close()


def test_cancel_token_secret_env_override():
    import subprocess
    env = {**os.environ, "CANCEL_TOKEN_SECRET": "shared-worker-secret-test",
           "PYTHONPATH": str(ROOT / "stickblade")}
    code = "import runtime; print(runtime.cancel_token_for('match-123'))"
    r1 = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    r2 = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    tok1 = r1.stdout.strip().splitlines()[-1]
    tok2 = r2.stdout.strip().splitlines()[-1]
    assert len(tok1) == 32 and tok1 == tok2

    env_other = {**env, "CANCEL_TOKEN_SECRET": "different-worker-secret"}
    r3 = subprocess.run([sys.executable, "-c", code], env=env_other, capture_output=True, text=True, check=True)
    assert r3.stdout.strip().splitlines()[-1] != tok1


def test_worker_flags_wall_clock_ceiling_and_survives_cancel_poll_errors(monkeypatch):
    import workers
    import conftest
    conftest.init_pygame()

    # Keep physics fast; simulate the wall-clock ceiling expiring right after
    # the match starts while is_cancelled() transiently fails.
    mid = server.store.create_match(
        "mock:duelist", "mock:berserker", ["tip"],
        blind=False, weapon="sword", match_length="full", seed=17,
    )
    runtime._live_init(mid)

    t0 = time.time()
    real_time = time.time
    sim_time_calls = {"n": 0}
    def fake_time():
        if sys._getframe(1).f_code.co_name == "run_simulation":
            sim_time_calls["n"] += 1
            # 1st call sets `deadline = t0 + 180`, 2nd sets `started_at`,
            # subsequent calls jump past the 180s ceiling.
            return t0 if sim_time_calls["n"] <= 2 else t0 + 200.0
        return real_time()

    monkeypatch.setattr(time, "time", fake_time)
    cancel_calls = {"n": 0}
    def flaky_is_cancelled(_mid):
        cancel_calls["n"] += 1
        raise RuntimeError("transient db blip")
    monkeypatch.setattr(server.store, "is_cancelled", flaky_is_cancelled)

    workers.run_simulation(mid)
    assert cancel_calls["n"] >= 1

    m = server.store.get_match(mid)
    assert m["status"] == "done"
    replay = server.store.get_replay(mid)
    assert replay["meta"]["wall_clock_ceiling_hit"] is True
    assert replay["meta"]["wall_clock_ceiling_s"] == 180
    assert replay["meta"]["cutoff_reason"] == "wall_clock_ceiling"
    assert replay["meta"]["provenance"]["wall_clock_ceiling_hit"] is True

    # Live status exposes the cutoff immediately before _delayed_clear runs.
    st = TestClient(server.app).get(f"/api/match/{mid}").json()
    assert st["cutoff_reason"] == "wall_clock_ceiling"
    assert st["wall_clock_ceiling_hit"] is True
    assert st["wall_clock_ceiling_s"] == 180
    runtime._live_clear(mid)


