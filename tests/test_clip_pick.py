"""Tests for tools/clip_pick.py — scoring, beats, words, integrity.

The interesting assertions are not "the score exists" but:
  * a comeback outranks a flat decision (the ordering must mean something),
  * a blind replay is refused until it has been voted (the leaderboard rule),
  * the caption only claims numbers that are in the replay,
  * the same match always gets the same headline (deterministic).
"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))

import clip_pick  # noqa: E402
from clip_pick import ClipRefused, beats, caption, check_eligible, headline  # noqa: E402
from clip_replay import Replay  # noqa: E402
from _clipfix import make_replay, write_replay  # noqa: E402

DEMO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "stickblade-web", "public", "demo_replay.json")


# ------------------------------------------------------------------ beats
def test_beats_find_blood_hit_and_finisher():
    b = beats(Replay(make_replay(n_frames=60, lethal=True)))
    assert b["first_blood"]["f"] == 12
    assert b["best_hit"]["d"] == 30.0
    assert b["finisher"]["l"] == 1
    assert b["finish"] == "ko"


def test_near_death_tracks_the_winners_lowest_hp():
    b = beats(Replay(make_replay(n_frames=60, winner=0, winner_low_hp=6.0)))
    assert b["near_death"]["hp"] <= 10.0
    assert 0 <= b["near_death"]["frame"] < 60


def test_points_decision_without_lethal_event():
    b = beats(Replay(make_replay(lethal=False)))
    assert b["finish"] == "points"
    assert b["finisher"] is not None          # last damaging hit


def test_real_demo_replay_is_parseable():
    r = Replay.load(DEMO)
    b = beats(r)
    assert b["turn"] >= 1
    assert b["duration_s"] > 1
    assert b["best_hit"]["d"] > 0


# ------------------------------------------------------------------ score
def test_every_score_has_a_reason_attached():
    s, why = clip_pick.score(Replay(make_replay()))
    assert s > 0
    assert why and all(isinstance(x, str) for x in why)


def test_comeback_outranks_a_flat_decision():
    comeback = Replay(make_replay(n_frames=60, winner_low_hp=5.0, lethal=True))
    flat = Replay(make_replay(n_frames=60, winner_low_hp=95.0, lethal=False))
    assert clip_pick.score(comeback)[0] > clip_pick.score(flat)[0]


def test_instant_match_is_penalised():
    quick = Replay(make_replay(n_frames=8, fps=15, winner_low_hp=5.0))
    normal = Replay(make_replay(n_frames=60, fps=15, winner_low_hp=5.0))
    assert clip_pick.score(quick)[0] < clip_pick.score(normal)[0]


def test_traits_pick_the_right_headline_family():
    r = Replay(make_replay(n_frames=60, winner_low_hp=5.0, lethal=True))
    assert clip_pick.trait_of(r, beats(r)) == clip_pick.TRAIT_COMEBACK
    r = Replay(make_replay(n_frames=60, winner_low_hp=80.0, lethal=True))
    assert clip_pick.trait_of(r, beats(r)) == clip_pick.TRAIT_KO


# ----------------------------------------------------------------- window
def test_window_is_bounded_by_the_requested_length():
    r = Replay(make_replay(n_frames=120, fps=15))     # 8 s
    start, end = clip_pick.clip_window(r, beats(r), seconds=4.0)
    assert (end - start) / r.fps <= 6.0              # at most 1.5x the request


def test_window_never_runs_past_the_end():
    r = Replay(make_replay(n_frames=30, fps=15))
    start, end = clip_pick.clip_window(r, beats(r), seconds=60.0)
    assert start >= 0 and end <= r.n_frames - 1


# ------------------------------------------------------------------ words
def test_headline_is_deterministic_and_mentions_the_winner():
    r = Replay(make_replay(winner=0), match_id="abc123abc123")
    a, b = headline(r), headline(r)
    assert a == b
    assert "DUELIST" in a.upper()


def test_blind_headline_never_names_a_model():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    text = headline(r)
    assert "GREEN" in text or "BLUE" in text
    assert "DUELIST" not in text.upper()
    assert "BOT:PRO" not in text.upper()


def test_caption_quotes_only_numbers_from_the_replay():
    r = Replay(make_replay(n_frames=60, winner_low_hp=12.5))
    b = beats(r)
    text = caption(r, b, link="https://example.test/arena")
    assert "12.5" in text                                  # winner's low HP
    assert f"{b['best_hit']['d']:g}" in text               # biggest hit
    assert "09de66effd02" in text                          # fingerprint
    assert "seed 101" in text
    assert "https://example.test/arena" in text
    assert "not a claim about real-world model capability" in text


def test_names_override_the_corner_labels_once_revealed():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    names = {0: "openai/gpt-4o-mini", 1: "meta-llama/llama-3.3-70b-instruct"}
    text = headline(r, beats(r), names)
    assert "GPT-4O-MINI" in text or "LLAMA-3.3-70B-INSTRUCT" in text
    assert "FIGHTER" not in text


def test_revealing_names_on_an_unvoted_blind_match_is_refused():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    with pytest.raises(ClipRefused):
        check_eligible(r, voted=set(), names={0: "a", 1: "b"})
    # ...and allowed once it has been voted
    check_eligible(r, voted={"abc123abc123"}, names={0: "a", 1: "b"})


def test_a_batch_does_not_repeat_one_hook_template(tmp_path):
    """Three clips of the same trait get the three different phrasings.

    Deliberately three, not four: there are only HOOK_VARIANTS phrasings per
    trait, so beyond that a repeat is inevitable and correct.
    """
    n = clip_pick.HOOK_VARIANTS
    paths = [write_replay(str(tmp_path / f"n{i}.json"), n_frames=50 + i * 4,
                          fps=15, seed=200 + i, winner_low_hp=5.0,
                          lethal=True) for i in range(n)]
    picked, _ = clip_pick.rank(paths)
    assert len(picked) == n
    variants = [(d["trait"], d["hook_variant"]) for d in picked]
    assert len(variants) == len(set(variants)), variants
    hooks = [d["headline"] for d in picked]
    assert len(hooks) == len(set(hooks)), hooks


# -------------------------------------------------------------- integrity
def test_blind_replay_is_refused_without_a_voted_manifest():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    with pytest.raises(ClipRefused) as exc:
        check_eligible(r)
    assert "blind" in str(exc.value)
    assert "abc123abc123" in str(exc.value)


def test_blind_replay_is_allowed_once_it_has_been_voted():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    check_eligible(r, voted={"abc123abc123"})             # no raise


def test_open_replay_needs_no_manifest():
    check_eligible(Replay(make_replay()), voted=None)


def test_override_is_explicit():
    r = Replay(make_replay(blind=True), match_id="abc123abc123")
    check_eligible(r, voted=None, allow_unvoted=True)


def test_voted_manifest_accepts_both_shapes(tmp_path):
    flat = tmp_path / "flat.json"
    flat.write_text(json.dumps(["aaa", "bbb"]), encoding="utf-8")
    assert clip_pick.load_voted(str(flat)) == {"aaa", "bbb"}

    keyed = tmp_path / "keyed.json"
    keyed.write_text(json.dumps({"voted": [{"match_id": "ccc"}, "ddd"]}),
                     encoding="utf-8")
    assert clip_pick.load_voted(str(keyed)) == {"ccc", "ddd"}


# ------------------------------------------------------------------- rank
def test_rank_orders_by_score_and_dedupes_identical_fights(tmp_path):
    good = write_replay(str(tmp_path / "good.json"), n_frames=60, fps=15,
                        winner_low_hp=4.0, lethal=True)
    same = write_replay(str(tmp_path / "copy_of_good.json"), n_frames=60,
                        fps=15, winner_low_hp=4.0, lethal=True)   # same fight
    meh = write_replay(str(tmp_path / "meh.json"), n_frames=60, fps=15,
                       winner_low_hp=90.0, lethal=False)

    picked, refused = clip_pick.rank([good, same, meh])
    assert len(picked) == 2, [p["path"] for p in picked]
    assert picked[0]["score"] >= picked[1]["score"]
    assert any("duplicate fight" in r for r in refused)


def test_rank_reports_garbage_instead_of_crashing(tmp_path):
    junk = tmp_path / "junk.json"
    junk.write_text(json.dumps({"not": "a replay"}), encoding="utf-8")
    picked, refused = clip_pick.rank([str(junk)])
    assert picked == []
    assert any("not a replay" in r for r in refused)


def test_rank_refuses_blind_replays_but_keeps_the_rest(tmp_path):
    blind = write_replay(str(tmp_path / "abc123abc123.json"), blind=True)
    blind_id = clip_pick.match_id_of(blind)
    subject = write_replay(str(tmp_path / "open.json"))
    picked, refused = clip_pick.rank([blind, subject])
    assert len(picked) == 1                      # only the non-blind one
    assert any("blind" in r for r in refused)


def test_match_id_falls_back_to_provenance(tmp_path):
    a = write_replay(str(tmp_path / "one.json"), seed=7)
    b = write_replay(str(tmp_path / "two.json"), seed=7)
    c = write_replay(str(tmp_path / "three.json"), seed=8)
    assert clip_pick.match_id_of(a) == clip_pick.match_id_of(b)
    assert clip_pick.match_id_of(a) != clip_pick.match_id_of(c)
    assert clip_pick.match_id_of(a).startswith("p")
