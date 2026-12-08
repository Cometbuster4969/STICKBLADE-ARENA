"""Synthetic replay fixtures for the clip-pipeline tests.

Real replays need the physics engine to produce; these fakes carry the same
*shape* (`frames` of [hp1, hp2, turn, over, x,y,a * bodies], `events`,
`thoughts`, `meta`) so the picker and the renderer can be tested without
pymunk, without pygame display setup and without a 1.7 MB fixture per case.
"""
from __future__ import annotations

import math

BODY_NAMES = ["torso", "head", "uarm", "farm", "off_uarm", "off_farm",
              "thigh_f", "shin_f", "thigh_b", "shin_b", "sword"]
FLAIL_EXTRA = ["flail_link0", "flail_link1", "flail_link2", "flail_ball"]


def _pose(x, flip=1, phase=0.0):
    """A plausible standing pose around x (world y-up, floor at y=64)."""
    sway = math.sin(phase) * 4
    out = {
        "torso": (x, 130 + sway, 0.10 * flip),
        "head": (x + 2 * flip, 196 + sway, 0.0),
        "uarm": (x + 12 * flip, 150 + sway, -0.4 * flip),
        "farm": (x + 26 * flip, 138 + sway, -0.9 * flip),
        "off_uarm": (x - 10 * flip, 150 + sway, 0.5 * flip),
        "off_farm": (x - 20 * flip, 136 + sway, 0.9 * flip),
        "thigh_f": (x + 8 * flip, 100, 0.2),
        "shin_f": (x + 10 * flip, 76, 0.05),
        "thigh_b": (x - 8 * flip, 100, -0.2),
        "shin_b": (x - 10 * flip, 76, -0.05),
        "sword": (x + 30 * flip, 150 + sway, 1.2 * flip),
    }
    return [out[n] for n in BODY_NAMES]


def make_replay(weapon="sword", n_frames=60, fps=15, winner=0,
                winner_low_hp=40.0, loser_hp=0.0, lethal=True, blind=False,
                seed=101, seed_fingerprint="09de66effd02", arrows=0,
                extra_events=(), turn_len=6, sharp=None):
    """Build a replay dict that looks like a real one to the pipeline."""
    nb = len(BODY_NAMES) + (len(FLAIL_EXTRA) if weapon == "flail" else 0)
    frames = []
    events = []
    for i in range(n_frames):
        p = i / max(1, n_frames - 1)
        turn = 1 + i // turn_len
        over = 1 if i == n_frames - 1 else 0
        hp = [100.0, 100.0]
        # the loser's HP drains; the winner dips to winner_low_hp then recovers
        hp[winner ^ 1] = max(loser_hp, 100.0 * (1.0 - p))
        dip = math.sin(math.pi * min(1.0, p * 1.15))
        hp[winner] = 100.0 - (100.0 - winner_low_hp) * dip
        row = [round(hp[0], 1), round(hp[1], 1), turn, over]
        for fi in range(2):
            x = 430 if fi == 0 else 850
            pose = _pose(x, 1 if fi == 0 else -1, p * 6 + fi)
            for bx, by, ba in pose:
                row += [round(bx, 1), round(by, 1), round(ba, 3)]
            if weapon == "flail":
                for k in range(4):
                    row += [round(x + 40 + k * 9, 1), round(150 - k * 6, 1), 0.4]
        if weapon == "bow":
            for fi in range(2):
                row.append(arrows)
                for k in range(arrows):
                    row += [500 + 40 * k, 150 - 10 * k, 0.2]
        frames.append(row)

    def ev(f, dmg, sharp_flag=0, lethal_flag=0, part="torso", side=0):
        return {"f": f, "k": "hit", "x": 640.0, "y": 150.0, "d": dmg,
                "s": sharp_flag, "l": lethal_flag, "part": part,
                "by": "Fighter A" if side == 0 else "Fighter B"}

    events.append(ev(max(1, n_frames // 5), 8.0, part="uarm"))
    events.append(ev(max(2, n_frames // 2), 12.5, sharp_flag=1, part="tip"))
    if lethal:
        events.append(ev(n_frames - 2, 30.0, sharp_flag=1, lethal_flag=1,
                         part="head"))
    events.extend(extra_events)
    events.append({"f": max(1, n_frames // 3), "k": "clash", "x": 640, "y": 140,
                   "d": 0, "s": 0, "l": 0, "part": ""})

    names = ("Fighter A", "Fighter B") if blind else ("mock:duelist", "bot:pro")
    return {
        "v": 2,
        "meta": {
            "width": 1280, "height": 720, "floor_y": 64, "fps": fps,
            "sharp": sharp if sharp is not None else ["tip"],
            "weapon": weapon, "arena": "normal",
            "winner": f"{names[winner]} WINS",
            "result": {"winner": names[winner],
                       "method": "kill" if lethal else "points",
                       "turns": 1 + (n_frames - 1) // turn_len,
                       "final_hp": {"Fighter A": 10.0, "Fighter B": 0.0}},
            "p1": {"name": names[0], "color": "#56dc82", "dark": "#2f7d4a",
                   "facing": 1},
            "p2": {"name": names[1], "color": "#5aa0ff", "dark": "#335f9c",
                   "facing": -1},
            "quips": {"a": "", "b": ""},
            "fallback_turns": 0,
            "total_turns": 1 + (n_frames - 1) // turn_len,
            "provenance": {"benchmark_version": "1.0", "physics_version": "1.0",
                           "prompt_version": 2,
                           "spec_fingerprint": seed_fingerprint, "seed": seed,
                           "model_requested_a": "mock:duelist",
                           "model_requested_b": "bot:pro"},
            "action_log": [{"turn": t_,
                            "a": {"action": "lunge", "footwork": "advance"},
                            "b": {"action": "block", "footwork": "hold"}}
                           for t_ in range(1, 2 + (n_frames - 1) // turn_len)],
            "match_length": "sprint",
        },
        "frames": frames,
        "events": events,
        "thoughts": [{"f": 0, "turn": 1, "a": "advance", "b": "hold"}],
        "_n_bodies": nb,
    }


def write_replay(path, **kw):
    import json
    data = make_replay(**kw)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    return path
