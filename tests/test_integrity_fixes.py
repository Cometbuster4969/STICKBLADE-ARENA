"""Replay-integrity fixes: auto-seed, unplayed-turn rollback, cutoff notes.

Matches cut off by the wall-clock ceiling used to fail three structural
checks on every replay: no seed was ever stored (the API never drew one),
the action log came up one entry short (the turn counter increments in
`_start_thinking` but the stamp runs at `_begin_sim`), and the terminal
frame lacked `over=1` (the cutoff path finished the match AFTER the tail
frames were recorded). These tests pin the fixes.
"""
import os
import tempfile
import types

import conftest                                            # noqa: F401

conftest.init_pygame()
os.environ.setdefault("STICKBLADE_DATA_DIR",
                      tempfile.mkdtemp(prefix="sba_integrity_"))

from fastapi.testclient import TestClient                   # noqa: E402

import benchmark as B                                       # noqa: E402
import brains                                               # noqa: E402
import config as C                                          # noqa: E402
import server                                               # noqa: E402
import workers                                              # noqa: E402

CLIENT = TestClient(server.app)


def _replay(turns=3, seed=1234, with_seed=True, log_short_by=0,
            terminal_over=1, cutoff=None):
    """A structurally complete v2 replay for benchmark.verify_replay."""
    hp = float(C.START_HP)
    frames = [[hp, hp, t, terminal_over if t == turns else 0]
              for t in range(1, turns + 1)]
    log = [{"turn": i,
            "a": {"action": "ready", "footwork": "hold"},
            "b": {"action": "ready", "footwork": "hold"}}
           for i in range(1, turns - log_short_by + 1)]
    prov = {"benchmark_version": B.BENCHMARK_VERSION,
            "physics_version": B.PHYSICS_VERSION,
            "prompt_version": brains.PROMPT_VERSION,
            "spec_fingerprint": B.SPEC_FINGERPRINT,
            "fallback_policy": "strict"}
    if with_seed:
        prov["seed"] = seed
    meta = {"total_turns": turns, "action_log": log, "provenance": prov}
    if cutoff:
        meta["cutoff_reason"] = cutoff
        meta["wall_clock_ceiling_s"] = 180
    return {"v": 2, "meta": meta, "frames": frames, "events": [],
            "thoughts": []}


# ---------------------------------------------------------- verify_replay
def test_complete_seeded_replay_passes_all_checks():
    rep = B.verify_replay(_replay())
    assert rep["ok"] is True, rep["notes"]
    assert all(rep["checks"].values())
    assert rep["seed"] == 1234


def test_missing_seed_fails_seed_present():
    rep = B.verify_replay(_replay(with_seed=False))
    assert rep["checks"]["seed_present"] is False
    assert rep["ok"] is False
    assert any("no seed" in n for n in rep["notes"])


def test_short_action_log_fails_and_is_explained():
    rep = B.verify_replay(_replay(turns=4, log_short_by=1))
    assert rep["checks"]["action_log_complete"] is False
    assert rep["ok"] is False
    assert any("3 entries for 4 turns" in n for n in rep["notes"])


def test_terminal_frame_without_over_fails_result_consistent():
    rep = B.verify_replay(_replay(terminal_over=0))
    assert rep["checks"]["result_consistent"] is False
    assert rep["ok"] is False


def test_cutoff_reason_is_surfaced_in_notes():
    rep = B.verify_replay(_replay(cutoff="wall_clock_ceiling"))
    assert any("wall_clock_ceiling" in n and "180s" in n
               for n in rep["notes"]), rep["notes"]


# ------------------------------------------------- workers cutoff rollback
def test_rollback_unplayed_turn_drops_the_inflight_counter():
    ns = types.SimpleNamespace(turn=20,
                               action_log=[{"turn": i} for i in range(1, 20)])
    workers._rollback_unplayed_turn(ns)
    assert ns.turn == 19


def test_rollback_unplayed_turn_is_a_noop_when_consistent():
    ns = types.SimpleNamespace(turn=19,
                               action_log=[{"turn": i} for i in range(1, 20)])
    workers._rollback_unplayed_turn(ns)
    assert ns.turn == 19


def test_worker_deadline_reads_the_fingerprinted_spec():
    """Spec 1.3: 300 s for every weapon — and the worker must read the
    ceiling from the fingerprinted spec instead of a hardcoded copy that
    can silently drift away from what is published."""
    ceilings = B.match_rules_spec()["wall_clock_ceiling_s"]
    assert ceilings == {"melee": 300, "bow": 300}
    assert workers.deadline_seconds_for("bow") == ceilings["bow"] == 300
    for w in ("sword", "dagger", "spear", "flail"):
        assert workers.deadline_seconds_for(w) == ceilings["melee"] == 300


# ------------------------------------------------------- /api/match seeds
def test_create_match_draws_a_seed_when_none_is_sent():
    r = CLIENT.post("/api/match", json={"model_a": "mock:duelist",
                                        "model_b": "mock:berserker",
                                        "sharp": ["tip"]})
    assert r.status_code == 200, r.text
    body = r.json()
    seed = body["seed"]
    assert isinstance(seed, int) and not isinstance(seed, bool)
    assert 0 <= seed <= 2 ** 31 - 1
    row = server.store.get_match(body["match_id"])
    assert row is not None and row["seed"] == seed
    assert server.MATCH_MODES[body["match_id"]]["seed"] == seed


def test_create_match_honors_an_explicit_seed():
    r = CLIENT.post("/api/match", json={"model_a": "mock:duelist",
                                        "model_b": "mock:berserker",
                                        "sharp": ["tip"], "seed": 42})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["seed"] == 42
    row = server.store.get_match(body["match_id"])
    assert row["seed"] == 42
