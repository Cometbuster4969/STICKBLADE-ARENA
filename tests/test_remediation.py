"""Audit regression cases: privacy, atomicity, versions, spend and replay truth."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import threading
import time

import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
import conftest
from storage import LocalStorage
import benchmark as B
import security


def done(store, a="alpha/model", b="beta/model", fp=None, blind=True):
    mid = store.create_match(a, b, ["tip"], blind=blind)
    if fp:
        with store._conn() as c:
            c.execute("UPDATE matches SET spec_fingerprint=? WHERE id=?", (fp, mid))
    store.finish_match(
        mid,
        "a",
        "points",
        1,
        {"meta": {"metrics": {"damage_dealt_a": 2, "damage_dealt_b": 1}}, "frames": []},
    )
    return mid


def test_sqlite_duplicate_votes_across_independent_connections(tmp_path):
    stores = [LocalStorage(str(tmp_path)) for _ in range(24)]
    mid = done(stores[0])
    barrier = threading.Barrier(len(stores))

    def cast(st):
        barrier.wait()
        return st.record_vote(
            mid, "a", axes={"entertainment": "b"}, confidence=4, voter_tier="expert"
        )

    with ThreadPoolExecutor(max_workers=len(stores)) as pool:
        results = list(pool.map(cast, stores))
    assert sum(not r.get("already_voted", False) for r in results) == 1
    with stores[0]._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 1
        v = c.execute("SELECT * FROM votes").fetchone()
        assert (v["entertainment"], v["confidence"], v["voter_tier"]) == (
            "b",
            4,
            "expert",
        )
    assert sum(r["wins"] for r in stores[0].leaderboard()) == 1


def test_sqlite_vote_and_elo_roll_back_together(tmp_path):
    st = LocalStorage(str(tmp_path))
    mid = done(st)
    with st._conn() as c:
        c.execute(
            "CREATE TRIGGER fail_rating BEFORE UPDATE ON elo BEGIN SELECT RAISE(ABORT,'injected'); END"
        )
    with pytest.raises(Exception, match="injected"):
        st.record_vote(mid, "a")
    with st._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM elo").fetchone()[0] == 0
        assert not c.execute("SELECT voted FROM matches WHERE id=?", (mid,)).fetchone()[
            0
        ]
        c.execute("DROP TRIGGER fail_rating")
    assert st.record_vote(mid, "a")["elo_change"]["alpha/model"] == 16


def test_version_isolation_and_historical_export(tmp_path):
    st = LocalStorage(str(tmp_path))
    old = done(st, fp="historical-spec")
    new = done(st)
    st.record_vote(old, "b")
    st.record_vote(new, "a")
    assert st.leaderboard()[0]["model"] == "alpha/model"
    assert (
        st.leaderboard(spec_fingerprint="historical-spec")[0]["model"] == "beta/model"
    )
    assert len(st.preference_pairs()) == 1
    assert len(st.preference_pairs(spec_fingerprint="historical-spec")) == 1
    with st._conn() as c:
        c.execute(
            "UPDATE matches SET prompt_version='historical-prompt' WHERE id=?", (old,)
        )
    assert (
        next(r for r in st.export_matches() if r["id"] == old)["prompt_version"]
        == "historical-prompt"
    )
    assert LocalStorage(str(tmp_path)).leaderboard() == st.leaderboard()


def test_public_surfaces_hide_identity_until_one_global_vote(tmp_path, monkeypatch):
    import server

    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(server, "store", st)
    mid = st.create_match(
        "IDENTITY-ALPHA", "IDENTITY-BETA", ["tip"], blind=True, seed=8
    )
    replay = {
        "v": 2,
        "meta": {
            "p1": {"name": "Fighter A"},
            "p2": {"name": "Fighter B"},
            "width": 1280,
            "height": 720,
            "sharp": ["tip"],
            "total_turns": 1,
            "provenance": {
                **B.provenance("IDENTITY-ALPHA", "IDENTITY-BETA", seed=8),
                "surprise_new_identity": "IDENTITY-ALPHA",
            },
            "telemetry": {"turns": [{"a": {"model": "IDENTITY-ALPHA"}}]},
            "quips": {"a": "I am IDENTITY-ALPHA"},
            "surprise_new_identity": "IDENTITY-ALPHA",
            "action_log": [
                {
                    "turn": 1,
                    "a": {"action": "ready", "new_field": "IDENTITY-ALPHA"},
                    "b": {"action": "ready"},
                }
            ],
            "metrics": {"damage_dealt_a": 2, "damage_dealt_b": 1},
        },
        "thoughts": [
            {"f": 0, "turn": 1, "a": "I am IDENTITY-ALPHA", "b": "IDENTITY-BETA"}
        ],
        "frames": [[100, 100, 1, 1]],
        "events": [
            {"f": 0, "k": "hit", "by": "Fighter A", "new_field": "IDENTITY-ALPHA"}
        ],
    }
    st.finish_match(
        mid, "a", "points", 1, replay, provenance=replay["meta"]["provenance"]
    )
    c = TestClient(server.app)
    for path in (
        f"/api/match/{mid}",
        f"/api/replay/{mid}",
        f"/api/integrity/{mid}",
        "/api/recent",
        "/api/export",
        "/api/export?fmt=csv",
        "/api/export?fmt=jsonl",
        "/api/model_stats",
        "/api/leaderboard/objective",
        "/api/data_quality",
    ):
        response = c.get(path)
        assert response.status_code == 200, (path, response.text)
        assert "IDENTITY-" not in response.text, (path, response.text)
    assert st.get_replay(mid) == replay, "serialization must not mutate research data"
    revealed = c.post(f"/api/vote/{mid}", json={"choice": "a", "voter_tier": "expert"})
    assert revealed.status_code == 200
    assert "IDENTITY-ALPHA" in c.get(f"/api/replay/{mid}").text
    assert mid in c.get("/api/export").text
    assert c.post(f"/api/vote/{mid}", json={"choice": "b"}).json()["already_voted"]


def request(peer="203.0.113.2", headers=()):
    return Request(
        {
            "type": "http",
            "client": (peer, 123),
            "headers": [(k.encode(), v.encode()) for k, v in headers],
        }
    )


def test_spoofed_forwarding_headers_are_ignored(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_CIDRS", raising=False)
    for header in ("x-real-ip", "cf-connecting-ip", "fly-client-ip", "x-forwarded-for"):
        assert (
            security.client_ip(request(headers=[(header, "1.2.3.4")])) == "203.0.113.2"
        )
    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    monkeypatch.setenv("TRUSTED_IP_HEADER", "x-real-ip")
    assert (
        security.client_ip(request("10.2.3.4", [("x-real-ip", "1.2.3.4")])) == "1.2.3.4"
    )
    assert (
        security.client_ip(request(headers=[("x-real-ip", "1.2.3.4")])) == "203.0.113.2"
    )


def test_diagnostics_require_admin_and_do_not_call_provider(monkeypatch):
    import server

    monkeypatch.setattr(security, "ADMIN_TOKEN", "test-secret")
    c = TestClient(server.app)
    for path in (
        "/api/debug/openrouter_ping?model=expensive/model",
        "/api/debug/brain_errors",
    ):
        assert c.get(path).status_code == 403
        assert c.get(path, headers={"X-Admin-Token": "wrong"}).status_code == 403


def test_tournament_reserves_all_match_slots_atomically(monkeypatch):
    monkeypatch.setattr(security, "ADMIN_TOKEN", "")
    monkeypatch.setattr(security, "_daily_rl", security.SlidingWindow(10, 86400))
    monkeypatch.setattr(security, "_match_rl", security.SlidingWindow(7, 3600))
    security.check_match_allowed(request(), 0, cost=7)
    assert len(security._daily_rl.hits["__global__"]) == 7
    with pytest.raises(HTTPException) as err:
        security.check_match_allowed(request(), 0, cost=3)
    assert err.value.status_code == 429
    assert len(security._daily_rl.hits["__global__"]) == 7, (
        "rejected IP must not burn global quota"
    )
    with pytest.raises(HTTPException) as err:
        security.check_match_allowed(request(), 0, cost=3, tournament_queue=2)
    assert err.value.status_code == 503


def test_replay_compatibility_order_and_missing_turns():
    prov = B.provenance("a", "b", seed=7)
    replay = {
        "meta": {
            "total_turns": 2,
            "provenance": prov,
            "action_log": [
                {"turn": 1, "a": {"action": "ready"}, "b": {"action": "ready"}},
                {"turn": 2, "a": {"action": "ready"}, "b": {"action": "ready"}},
            ],
        },
        "frames": [[100, 100, 1, 0], [90, 90, 2, 1]],
    }
    rep = B.verify_replay(replay)
    assert (
        rep["ok"]
        and rep["verification_level"] == "structural"
        and not rep["deterministic_verified"]
    )
    for key, value in [
        ("physics_version", "999"),
        ("prompt_version", "999"),
        ("spec_fingerprint", "WRONG"),
    ]:
        bad = deepcopy(replay)
        bad["meta"]["provenance"][key] = value
        assert not B.verify_replay(bad)["checks"]["version_pinned"]
    for entries in (
        [replay["meta"]["action_log"][0]],
        list(reversed(replay["meta"]["action_log"])),
        [replay["meta"]["action_log"][0]] * 2,
    ):
        bad = deepcopy(replay)
        bad["meta"]["action_log"] = entries
        assert not B.verify_replay(bad)["checks"]["action_log_complete"]
    bad = deepcopy(replay)
    bad["frames"][0][0] = float("nan")
    assert not B.verify_replay(bad)["ok"]


@pytest.mark.parametrize(
    "weapon,arena", [("sword", "normal"), ("bow", "low_gravity"), ("flail", "ice")]
)
def test_actual_reconstruction_and_tamper_detection(weapon, arena):
    conftest.init_pygame()
    from test_replay_determinism import run
    from replay_verifier import reconstruct

    _, replay = run(seed=47, weapon=weapon, arena=arena)
    assert reconstruct(replay)["deterministic_verified"]
    bad = deepcopy(replay)
    bad["frames"][0][4] += 1
    assert not reconstruct(bad)["deterministic_verified"]
    legacy = deepcopy(replay)
    for e in legacy["meta"]["action_log"]:
        e.pop("thinking_steps")
    assert not reconstruct(legacy)["deterministic_verified"]


def test_usage_is_per_decision_and_covers_failed_attempts(monkeypatch):
    import brains

    class Fake(brains.Brain):
        label = "fake"
        model = "fake/model"

        def __init__(self):
            super().__init__(["tip"])
            self.n = 0

        def decide(self, state):
            self.n += 1
            self._record_usage(100, 10)
            if self.n == 1:
                raise ValueError("billed parse error")
            return {"action": "ready", "footwork": "hold", "thought": "fake"}

    monkeypatch.setattr(brains, "_buddies_for", lambda *a, **k: [])
    b = Fake()
    first = b.decide_with_timeout({})
    second = b.decide_with_timeout({})
    assert first["_usage"] == {
        "prompt_tokens": 200,
        "completion_tokens": 20,
        "calls": 2,
    }
    assert second["_usage"] == {
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "calls": 1,
    }
    assert b.usage_snapshot() == {
        "prompt_tokens": 300,
        "completion_tokens": 30,
        "calls": 3,
    }


def test_billed_buddy_attempts_are_included(monkeypatch):
    import brains

    class Fake(brains.Brain):
        label = "fake"
        model = "fake/main"

        def decide(self, state):
            self._record_usage(80, 8)
            raise ValueError("billed error")

    class Buddy(brains.Brain):
        label = "buddy"
        model = "fake/buddy"

        def __init__(self, *args, **kwargs):
            super().__init__(["tip"])

        def decide(self, state):
            self._record_usage(30, 3)
            return {"action": "ready", "footwork": "hold", "thought": "ok"}

    monkeypatch.setattr(brains, "_buddies_for", lambda *a, **k: ["fake/buddy"])
    monkeypatch.setattr(brains, "OpenRouterBrain", Buddy)
    result = Fake(["tip"]).decide_with_timeout({})
    assert result["_usage"] == {
        "prompt_tokens": 190,
        "completion_tokens": 19,
        "calls": 3,
    }
    assert result["_model_used"] == "fake/buddy"


def test_live_hit_names_use_correct_canvas_side(monkeypatch):
    import server
    from types import SimpleNamespace

    mid = "a" * 12
    server._live_init(mid)
    a = SimpleNamespace(name="Fighter A", hp=90)
    b = SimpleNamespace(name="Fighter B", hp=80)
    server._live_publish_turn(
        mid, {"turn": 1, "hits": [{"attacker": "Fighter A", "damage": 10}]}, a, b, False
    )
    assert server._live_snapshot(mid)["log"][0]["hits"][0]["by"] == "a"


def test_strict_eligibility_is_persisted_before_a_match_can_be_voted(
    tmp_path, monkeypatch
):
    st = LocalStorage(str(tmp_path))
    mid = st.create_match("a", "b", ["tip"], fallback_policy="strict")
    original = st.set_provenance

    def persist(mid, prov):
        assert st.get_match(mid)["status"] != "done"
        assert st.record_vote(mid, "a") is None
        original(mid, prov)

    monkeypatch.setattr(st, "set_provenance", persist)
    st.finish_match(
        mid, "a", "points", 1, {"meta": {}}, provenance={"ranking_eligible": False}
    )
    assert st.record_vote(mid, "a")["ranking_excluded"]
    assert st.leaderboard() == []


def test_reconstruction_records_variable_provider_wait_steps():
    conftest.init_pygame()
    from main import Match
    from recorder import ReplayRecorder, RecordingFX
    from replay_verifier import reconstruct
    import config as C

    rec = ReplayRecorder(every=2)
    fx = RecordingFX(rec)
    m = Match(
        "mock:duelist",
        "mock:berserker",
        ["tip"],
        fx,
        seed=13,
        match_length="sprint",
        log_path="/dev/null",
    )
    rec.attach(m)
    while m.phase != Match.PH_OVER:
        pending = None
        if m.phase == Match.PH_THINK and m._thinking_steps < (m.turn * 3) * C.SUBSTEPS:
            pending = m.pending
            m.pending = {}
        m.update(1 / 60, False)
        if pending is not None:
            m.pending = pending
        fx.update(1 / 60)
        rec.tick()
    for _ in range(60):
        m.update(1 / 60, False)
        fx.update(1 / 60)
        rec.tick()
    replay = rec.build()
    assert len({e["thinking_steps"] for e in replay["meta"]["action_log"]}) > 1
    assert reconstruct(replay)["deterministic_verified"]
    bad = deepcopy(replay)
    bad["meta"]["action_log"][0]["thinking_steps"] += C.SUBSTEPS
    assert not reconstruct(bad)["deterministic_verified"]


def test_joint_mode_reconstructs_stored_joint_actions():
    from simcore import run_headless_match
    from replay_verifier import reconstruct

    _, replay = run_headless_match(
        "mock:duelist", "mock:berserker", mode="joint", seed=19, match_length="sprint"
    )
    assert reconstruct(replay)["deterministic_verified"]


def test_public_flip_pinning_is_forbidden_but_admin_can_pin(monkeypatch, tmp_path):
    import server
    import queue

    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(server, "store", st)
    monkeypatch.setattr(server, "jobs", queue.Queue())
    monkeypatch.setattr(security, "ADMIN_TOKEN", "test-admin")
    c = TestClient(server.app)
    body = {
        "model_a": "mock:duelist",
        "model_b": "bot:pro",
        "sharp": ["tip"],
        "flip": False,
    }
    assert c.post("/api/match", json=body).status_code == 403
    assert (
        c.post(
            "/api/match", json=body, headers={"X-Admin-Token": "test-admin"}
        ).status_code
        == 200
    )


def test_costs_cannot_call_an_unreported_failed_ladder_free():
    import costs

    row = {
        "created": time.time(),
        "provider_used_a": "scripted",
        "provider_used_b": "scripted",
        "usage_complete_a": False,
        "api_calls_a": 0,
        "prompt_tokens_a": 0,
    }
    out = costs.rollup([row])
    assert not out["complete"] and out["matches_without_usage"] == 1


def test_trusted_xff_does_not_accept_spoofed_leftmost_element(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    monkeypatch.setenv("TRUSTED_IP_HEADER", "x-forwarded-for")
    assert (
        security.client_ip(
            request("10.1.1.1", [("x-forwarded-for", "1.2.3.4, 203.0.113.5, 10.2.2.2")])
        )
        == "203.0.113.5"
    )


def test_offline_cli_accepts_the_simulate_envelope(tmp_path):
    import subprocess
    import sys
    import json
    from test_replay_determinism import run

    _, replay = run(seed=91)
    path = tmp_path / "simulation.json"
    path.write_text(json.dumps({"summary": {}, "replay": replay}))
    result = subprocess.run(
        [sys.executable, str(conftest.ROOT / "tools/verify_replay.py"), str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["deterministic_verified"]
