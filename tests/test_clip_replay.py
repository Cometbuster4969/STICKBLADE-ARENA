"""Tests for the clip pipeline's replay layer (tools/clip_replay.py).

The parsing rules here are duplicated from `player.js` (which duplicates
`weapons.py`), so these tests pin the *frame layout* — body stride, weapon
extras, the bow arrow block — because a silent drift would corrupt every
clip rather than raise an error.
"""
from __future__ import annotations

import json
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))

import clip_replay  # noqa: E402
from clip_replay import (Replay, Timeline, blend_pose, hex_rgb, lerp_angle,  # noqa: E402
                         shade)
from _clipfix import make_replay  # noqa: E402


# ------------------------------------------------------------------ colour
def test_hex_rgb_and_shade():
    assert hex_rgb("#56dc82") == (86, 220, 130)
    assert hex_rgb("#fff") == (255, 255, 255)
    assert hex_rgb((10, 20, 30)) == (10, 20, 30)
    assert hex_rgb("rgb(1, 2, 3)") == (1, 2, 3)
    assert shade((100, 100, 100), 0.5) == (50, 50, 50)
    assert shade((250, 10, 10), 2.0) == (255, 20, 20)      # clamped


# ------------------------------------------------------------------ layout
def test_sword_frame_layout_matches_recorder():
    r = Replay(make_replay())
    assert r.nbodies == 11
    x, y, a = r.body(0, 0, 0)
    raw = r.frames[0]
    assert (raw[4], raw[5], raw[6]) == (x, y, a)
    # last body of fighter B ends exactly at the end of the frame
    assert len(raw) == 4 + 2 * 11 * 3


def test_flail_frames_carry_four_extra_bodies():
    r = Replay(make_replay(weapon="flail"))
    assert r.nbodies == 15
    assert len(r.frames[0]) == 4 + 2 * 15 * 3
    ball = r.body(0, 0, 14)
    link = r.body(0, 0, 11)
    assert ball[0] > link[0]           # fixture lays the chain out to the right


def test_bow_arrows_block_is_parsed():
    r = Replay(make_replay(weapon="bow", arrows=2))
    arrows = r.arrows(0, 0)
    assert len(arrows) == 2
    assert r.arrows(0, 1) == arrows
    assert Replay(make_replay()).arrows(0, 0) == []


def test_unknown_replay_is_rejected():
    with pytest.raises(ValueError):
        Replay({"meta": {}})
    with pytest.raises(ValueError):
        Replay([])


def test_wrapped_run_match_output_is_unwrapped(tmp_path):
    path = tmp_path / "wrapped.json"
    path.write_text(json.dumps({"summary": {"x": 1},
                                "replay": make_replay()}), encoding="utf-8")
    r = Replay.load(str(path))
    assert r.n_frames == 60


# ------------------------------------------------------------- semantics
def test_who_won_blind_and_finish_flags():
    r = Replay(make_replay(winner=1))
    assert r.winner_side == 1
    assert r.finish == "ko"
    assert r.blind is False

    blind = Replay(make_replay(blind=True))
    assert blind.blind is True
    assert blind.label(0) == "Fighter A"
    assert blind.corner(0) == "GREEN"


def test_actions_are_exposed_per_turn():
    r = Replay(make_replay())
    acts = r.actions(1)
    assert acts["a"]["action"] == "lunge"
    assert acts["b"]["footwork"] == "hold"
    assert r.actions(999) == {"a": {}, "b": {}}


# ---------------------------------------------------------- interpolation
def test_lerp_angle_takes_the_short_way_round():
    a = math.radians(170)
    b = math.radians(-170)
    mid = lerp_angle(a, b, 0.5)
    # halfway between 170 and -170 is 180, not 0
    assert abs(abs(mid) - math.pi) < 1e-6


def test_blend_pose_is_linear_and_preserves_length():
    pa = [(0.0, 0.0, 0.0), (10.0, 10.0, 0.0)]
    pb = [(2.0, 4.0, 0.5), (20.0, 0.0, 1.0)]
    out = blend_pose(pa, pb, 0.25)
    assert len(out) == 2
    assert out[0][0] == pytest.approx(0.5)
    assert out[0][1] == pytest.approx(1.0)
    assert out[1][2] == pytest.approx(0.25)


# ---------------------------------------------------------------- timeline
def test_timeline_maps_source_to_output_frames():
    r = Replay(make_replay(n_frames=60, fps=15))     # 4 s at 15 fps
    tl = Timeline(r, start=0, end=59.0, out_fps=30, tail_s=1.0)
    assert tl.body_frames == 118                      # 59/15 s ≈ 3.93 s → 118
    assert tl.tail_frames == 30
    assert tl.total_frames == tl.body_frames + tl.tail_frames

    f0, f1, alpha, tail = tl.sample(0)
    assert (f0, f1, alpha, tail) == (0, 0, 0.0, False)

    f0, f1, alpha, tail = tl.sample(1)
    assert f0 == 0 and f1 == 1 and 0 < alpha < 1      # 15 fps upsampled to 30

    last = tl.sample(tl.body_frames)
    assert last[3] is True                            # end card
    assert tl.out_index_of_src(0) == 0


def test_timeline_respects_a_trimmed_window():
    r = Replay(make_replay(n_frames=60, fps=15))
    tl = Timeline(r, start=15.0, end=45.0, out_fps=30, tail_s=0.0)
    assert tl.time_of_src(15.0) == 0.0
    assert tl.time_of_src(30.0) == pytest.approx(1.0)
    assert tl.sample(tl.body_frames - 1)[3] is False
