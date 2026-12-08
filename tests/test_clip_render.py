"""Tests for the 9:16 renderer and the synthesised soundtrack.

Rendering is deterministic by design (same replay in, same PNG out), which
is what makes it testable at all: the interesting assertions are the camera
maths and that two renders of the same fight are byte-identical. The heavy
ffmpeg encode is exercised by hand, not in CI — it is I/O, not logic.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pytest  # noqa: E402

# numpy ships in tools/requirements-clips.txt, not in the backend's; skip the
# audio tests cleanly rather than exploding a plain `pytest` run.
np = pytest.importorskip("numpy", reason="numpy is a clip-tool dependency")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))

import clip_sfx  # noqa: E402
from clip_replay import Replay, Timeline  # noqa: E402
from _clipfix import make_replay, write_replay  # noqa: E402

pygame = pytest.importorskip("pygame", reason="pygame is a backend dependency")
import clip_render  # noqa: E402


# ------------------------------------------------------------------ camera
def test_camera_fits_the_content_into_the_viewport():
    # Two fighters 250 units apart, each ~130 tall, viewport 1080x1200.
    cx, cy, s = clip_render.solve_camera((300, 60, 550, 200), 1280, 720,
                                         1080, 1200)
    span = (550 - 300 + 2 * clip_render.CAM_PAD)
    assert s == pytest.approx(1080 / span, rel=0.02)
    assert 300 < cx < 550


def test_camera_zoom_is_clamped_both_ways():
    _, _, wide = clip_render.solve_camera((0, 0, 1280, 720), 1280, 720, 1080, 1200)
    assert wide == pytest.approx(clip_render.CAM_S_MIN)

    _, _, tight = clip_render.solve_camera((600, 120, 606, 126), 1280, 720, 1080, 1200)
    assert tight == pytest.approx(clip_render.CAM_S_MAX)


def test_camera_never_pans_past_the_arena_walls():
    # A lone fighter hard against the left wall must not show void to the left.
    cx, _, s = clip_render.solve_camera((70, 60, 90, 200), 1280, 720, 1080, 1200)
    half_w = 1080 / (2 * s)
    assert cx - half_w >= -0.001
    assert cx + half_w <= 1280 + 0.001


def test_ground_anchor_puts_the_floor_line_low_in_the_frame():
    _, cy, s = clip_render.solve_camera(
        (300, 60, 550, 200), 1280, 720, 1080, 1200, ground_y=64)
    screen_y = 1200 / 2 + (cy - 64) * s       # viewport-local y of the floor
    assert screen_y == pytest.approx(
        1200 * clip_render.CAM_GROUND_FRAC, abs=1.0)


def test_camera_eases_instead_of_jumping():
    cam = clip_render.Camera(1280, 720, 1080, 1200, ground_y=64)
    cam.update((300, 60, 550, 200), 1 / 30)
    first = cam.s
    target = clip_render.solve_camera((300, 60, 550, 200), 1280, 720,
                                      1080, 1200, ground_y=64)[2]
    assert first == pytest.approx(target)      # first frame snaps into place

    cam.update((300, 60, 340, 200), 1 / 30)    # fighters close in -> zoom in
    zoomed = cam.s
    assert target < zoomed < clip_render.CAM_S_MAX   # one frame moved part-way


def test_camera_frames_both_fighters_when_they_are_close_enough():
    near = [[(300, 60, 0)], [(480, 60, 0)]]          # 180 units apart
    bbox = clip_render._camera_target(near, _cam(400), False, {"winner_side": 0})
    assert bbox[0] <= 300 and bbox[2] >= 480


def test_camera_follows_one_fighter_when_they_are_far_apart():
    """Two fighters 600 units apart cannot both be framed legibly at 1080px."""
    far = [[(200, 60, 0)], [(800, 60, 0)]]
    cam = _cam(200)                                   # currently on the left one
    bbox = clip_render._camera_target(far, cam, False, {"winner_side": 0})
    assert bbox[2] <= 220                             # tight on the near fighter
    assert bbox[0] >= 190


def test_end_card_frames_the_winner_only():
    poses = [[(200, 60, 0)], [(800, 60, 0)]]
    bbox = clip_render._camera_target(poses, _cam(400), True, {"winner_side": 1})
    assert bbox[0] >= 790


def _cam(cx):
    cam = clip_render.Camera(1280, 720, 1080, 1200, ground_y=64)
    cam.cx = cx
    return cam


def test_fighter_labels_use_the_database_names_once_revealed():
    r = Replay(make_replay(blind=True))
    assert clip_render.fighter_label(r, 0) == "FIGHTER A"
    assert clip_render.fighter_label(r, 1) == "FIGHTER B"
    names = {0: "openai/gpt-4o-mini", 1: "meta-llama/llama-3.3-70b-instruct"}
    assert clip_render.fighter_label(r, 0, names) == "GPT-4O-MINI"
    assert clip_render.fighter_label(r, 1, names) == "LLAMA-3.3-70B-INSTRUCT"


# ---------------------------------------------------------------- render
@pytest.fixture(scope="module")
def sword_replay(tmp_path_factory):
    p = tmp_path_factory.mktemp("clip") / "sword.json"
    write_replay(str(p), n_frames=60, fps=15, winner_low_hp=8.0)
    return str(p)


def test_still_render_is_1080x1920(sword_replay, tmp_path):
    out = tmp_path / "still.png"
    clip_render.still(sword_replay, str(out), seconds=1.0)
    surf = pygame.image.load(str(out))
    assert (surf.get_width(), surf.get_height()) == (1080, 1920)


def test_still_renders_with_revealed_names(tmp_path):
    p = tmp_path / "abc123abc123.json"
    write_replay(str(p), blind=True, n_frames=40, fps=15)
    out = tmp_path / "named.png"
    clip_render.still(str(p), str(out), seconds=0.8,
                      names={0: "mock:duelist", 1: "bot:pro"})
    assert out.exists() and out.stat().st_size > 1000


def test_two_renders_of_the_same_frame_are_identical(sword_replay, tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    clip_render.still(sword_replay, str(a), seconds=1.0)
    clip_render.still(sword_replay, str(b), seconds=1.0)
    assert a.read_bytes() == b.read_bytes()


def test_blind_replay_holds_its_headline_through_the_render(tmp_path):
    """The hook is drawn from meta only — a blind replay can't leak a name."""
    p = tmp_path / "abc123abc123.json"
    write_replay(str(p), blind=True, n_frames=40, fps=15)
    r = Replay.load(str(p))
    from clip_pick import beats, headline
    hook = headline(r, beats(r))
    assert "DUELIST" not in hook.upper() and "PRO" not in hook.upper()


@pytest.mark.parametrize("weapon,arrows", [("flail", 0), ("bow", 2),
                                           ("dagger", 0), ("spear", 0)])
def test_every_weapon_renders_without_crashing(tmp_path, weapon, arrows):
    p = tmp_path / f"{weapon}.json"
    write_replay(str(p), weapon=weapon, arrows=arrows, n_frames=40, fps=15)
    out = tmp_path / f"{weapon}.png"
    clip_render.still(str(p), str(out), seconds=0.8)
    assert out.exists() and out.stat().st_size > 1000


# ------------------------------------------------------------------- sfx
@pytest.fixture(scope="module")
def track(sword_replay):
    r = Replay.load(sword_replay)
    tl = Timeline(r, start=0, end=59, out_fps=30, tail_s=1.0)
    return clip_sfx.build_track(r, tl, out_fps=30)


def test_track_length_matches_the_clip(track, sword_replay):
    samples, sr = track
    r = Replay.load(sword_replay)
    tl = Timeline(r, start=0, end=59, out_fps=30, tail_s=1.0)
    expected = tl.total_frames / 30.0 * sr
    assert abs(len(samples) - expected) < 0.02 * sr


def test_track_is_normalised_and_non_silent(track):
    samples, _ = track
    peak = float(np.max(np.abs(samples)))
    assert 0.01 < peak <= 0.9 + 1e-6


def test_track_is_deterministic(sword_replay, track):
    r = Replay.load(sword_replay)
    tl = Timeline(r, start=0, end=59, out_fps=30, tail_s=1.0)
    again, _ = clip_sfx.build_track(r, tl, out_fps=30)
    assert np.array_equal(track[0], again)


def test_hit_sfx_scales_with_damage_and_differs_by_sharpness():
    blunt = clip_sfx.hit(5, sharp=False, rng=clip_sfx._rng("x"))
    heavy = clip_sfx.hit(50, sharp=False, rng=clip_sfx._rng("x"))
    sharp = clip_sfx.hit(5, sharp=True, rng=clip_sfx._rng("x"))
    assert np.max(np.abs(heavy)) > np.max(np.abs(blunt))
    assert not np.array_equal(blunt, sharp)


def test_wav_roundtrip(tmp_path):
    import wave
    p = tmp_path / "a.wav"
    samples = np.linspace(-0.5, 0.5, 4800, dtype=np.float32)
    clip_sfx.write_wav(str(p), samples)
    with wave.open(str(p), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == clip_sfx.SR
        assert w.getnframes() == 4800


def test_ffmpeg_lookup_is_reported_honestly():
    exe = clip_render.ffmpeg_exe()
    assert exe is None or os.path.exists(exe) or exe.endswith("ffmpeg")
