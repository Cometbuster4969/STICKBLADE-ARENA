"""Replay parsing shared by the clip pipeline.

A replay JSON is pure data — `{meta, frames, events, thoughts}` — and every
frame carries the full pose of both ragdolls (see `stickblade/recorder.py`).
Nothing here simulates anything: the frames were recorded once, at match
time, and a clip is a *re-drawing* of those frames. That is why this tool
needs no physics engine, no provider API key and no re-run of the match.

The body order, limb sizes and weapon geometry are mirrored from
`stickblade-web/public/player.js`, which is itself mirrored from
`stickblade/weapons.py`. They are duplicated rather than imported because
the clip renderer must run without pygame-adjacent engine imports, and a
drift between the two would be a visual bug in a social clip, not a
correctness bug in a published result. If you change limb geometry, change
it in all three places and compare one rendered frame.
"""
from __future__ import annotations

import json
import math

# --- geometry mirrored from player.js (which mirrors weapons.py) -----------
BODY = ["torso", "head", "uarm", "farm", "off_uarm", "off_farm",
        "thigh_f", "shin_f", "thigh_b", "shin_b", "sword"]
FLAIL_EXTRA = 4                      # 3 chain links + ball, appended per fighter
HALF = {"torso": 28, "uarm": 13, "farm": 12, "off_uarm": 13, "off_farm": 12,
        "thigh_f": 15, "shin_f": 15, "thigh_b": 15, "shin_b": 15}
WIDTHS = {"torso": 12, "uarm": 9, "farm": 8, "off_uarm": 8, "off_farm": 7,
          "thigh_f": 10, "shin_f": 9, "thigh_b": 9, "shin_b": 8}
DARKSET = {"off_uarm", "off_farm", "thigh_b", "shin_b"}
HEAD_R = 12
START_HP = 100

WEAPON_GEO = {
    "sword": {"pommel": -34, "handle": -26, "tip": 52, "tipFrac": 0.72,
              "w": 5, "hilt": True},
    "dagger": {"pommel": -18, "handle": -12, "tip": 22, "tipFrac": 0.55,
               "w": 4, "hilt": True},
    "spear": {"pommel": -10, "handle": -6, "tip": 98, "tipFrac": 0.85,
              "w": 4, "hilt": False},
}

# Back-to-front draw order: back legs/arms, torso, front legs/arms.
# (The head and the weapon are drawn separately, on top.)
DRAW_ORDER = [8, 9, 4, 5, 0, 6, 7, 2, 3]

OFF = 4                              # hp1, hp2, turn, over
STRIDE = 3                           # x, y, angle per body

BLIND_NAMES = {"Fighter A", "Fighter B"}


def hex_rgb(css):
    """'#56dc82' -> (86, 220, 130). Tolerates 'rgb(...)' and tuples."""
    if isinstance(css, (tuple, list)):
        return tuple(int(v) for v in css[:3])
    s = str(css).strip()
    if s.startswith("#"):
        s = s[1:]
        if len(s) == 3:
            s = "".join(ch * 2 for ch in s)
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    if s.lower().startswith("rgb"):
        nums = s[s.index("(") + 1:s.rindex(")")].split(",")
        return tuple(int(float(v)) for v in nums[:3])
    raise ValueError(f"not a colour: {css!r}")


def shade(rgb, f):
    """player.js's shade(): multiply a colour toward black."""
    return tuple(max(0, min(255, int(v * f))) for v in rgb[:3])


class Replay:
    """Read-only view over one replay JSON.

    All indexing helpers take *source* frame numbers (the indices that
    `frames`/`events`/`thoughts` already use); the output timeline and its
    resampling live in `Timeline`.
    """

    def __init__(self, data, match_id=None):
        # `tools/run_match.py simulate --format frames` writes
        # {"summary": ..., "replay": {...}}; storage.get_replay() returns the
        # bare replay. Accept both so a corpus can mix the two.
        if isinstance(data, dict) and "frames" not in data:
            for key in ("replay", "match"):
                if isinstance(data.get(key), dict) and "frames" in data[key]:
                    data = data[key]
                    break
        if not isinstance(data, dict) or "frames" not in data:
            raise ValueError("not a replay: missing 'frames'")
        self.data = data
        self.meta = data.get("meta") or {}
        self.frames = data["frames"]
        self.events = data.get("events") or []
        self.thoughts = data.get("thoughts") or []
        self.weapon = self.meta.get("weapon") or "sword"
        self.match_id = match_id or self.meta.get("match_id") or ""
        self.nbodies = len(BODY) + (FLAIL_EXTRA if self.weapon == "flail" else 0)
        self.fps = int(self.meta.get("fps") or 30)
        self.width = int(self.meta.get("width") or 1280)
        self.height = int(self.meta.get("height") or 720)
        self.floor_y = float(self.meta.get("floor_y") or 64)
        self.p1 = self.meta.get("p1") or {"name": "Fighter A", "color": "#56dc82",
                                          "dark": "#2f7d4a", "facing": 1}
        self.p2 = self.meta.get("p2") or {"name": "Fighter B", "color": "#5aa0ff",
                                          "dark": "#335f9c", "facing": -1}
        self.cols = (hex_rgb(self.p1.get("color", "#56dc82")),
                     hex_rgb(self.p2.get("color", "#5aa0ff")))
        self.darks = (hex_rgb(self.p1.get("dark", "#2f7d4a")),
                      hex_rgb(self.p2.get("dark", "#335f9c")))
        self.sharp = list(self.meta.get("sharp") or [])
        self.by_frame = {}
        for e in self.events:
            self.by_frame.setdefault(int(e.get("f", 0)), []).append(e)
        # per-turn decisions: {turn: {"a": {action, footwork}, "b": {...}}}
        self.action_log = {}
        for entry in (self.meta.get("action_log") or []):
            try:
                self.action_log[int(entry.get("turn"))] = entry
            except (TypeError, ValueError):
                continue

    # ---------------------------------------------------------------- load
    @classmethod
    def load(cls, path, match_id=None):
        with open(path, "r", encoding="utf-8") as fh:
            return cls(json.load(fh), match_id=match_id)

    # ------------------------------------------------------------- frames
    @property
    def n_frames(self):
        return len(self.frames)

    @property
    def last_index(self):
        return max(0, len(self.frames) - 1)

    def hp(self, fi):
        """(hp1, hp2) at source frame `fi`."""
        f = self.frames[int(fi)]
        return float(f[0]), float(f[1])

    def turn(self, fi):
        return int(self.frames[int(fi)][2])

    def over(self, fi):
        return bool(self.frames[int(fi)][3])

    def body(self, fi, fighter, bi):
        """(x, y, angle) for body `bi` of `fighter` (0 = p1, 1 = p2)."""
        o = OFF + (fighter * self.nbodies + bi) * STRIDE
        f = self.frames[int(fi)]
        return float(f[o]), float(f[o + 1]), float(f[o + 2])

    def pose(self, fi, fighter):
        return [self.body(fi, fighter, bi) for bi in range(self.nbodies)]

    def arrows(self, fi, fighter):
        if self.weapon != "bow":
            return []
        f = self.frames[int(fi)]
        o = OFF + 2 * self.nbodies * STRIDE
        for f_i in (0, 1):
            n = int(f[o])
            o += 1
            if f_i == fighter:
                return [(f[o + i * 3], f[o + i * 3 + 1], f[o + i * 3 + 2])
                        for i in range(n)]
            o += n * 3
        return []

    def local(self, b, lx, ly):
        """Body-local (x forward, y along limb) -> world, as player.js does."""
        c, s = math.cos(b[2]), math.sin(b[2])
        return b[0] + lx * c - ly * s, b[1] + lx * s + ly * c

    # --------------------------------------------------------- semantics
    @property
    def blind(self):
        """True when the stored replay hides model identities."""
        return (self.p1.get("name") in BLIND_NAMES
                or self.p2.get("name") in BLIND_NAMES)

    @property
    def winner_side(self):
        """0 / 1 / None — which *canvas* slot won, from the replay alone."""
        res = self.meta.get("result") or {}
        name = res.get("winner")
        if not name:
            w = self.meta.get("winner") or ""
            for side, p in ((0, self.p1), (1, self.p2)):
                if p.get("name") and str(p["name"]).split(" WINS")[0] in w:
                    return side
            return None
        if name == self.p1.get("name"):
            return 0
        if name == self.p2.get("name"):
            return 1
        return None

    @property
    def finish(self):
        """'ko' when some event was lethal, 'points' otherwise."""
        return "ko" if any(int(e.get("l") or 0) for e in self.events) else "points"

    @property
    def duration(self):
        return self.n_frames / float(self.fps or 30)

    def provenance(self):
        return self.meta.get("provenance") or {}

    def actions(self, turn):
        """Per-side decision for a turn: {"a": {"action": ..}, "b": ...}."""
        entry = self.action_log.get(int(turn)) or {}
        return {"a": entry.get("a") or {}, "b": entry.get("b") or {}}

    def label(self, side):
        """Display name for a canvas slot, blinded if the replay is."""
        p = self.p1 if side == 0 else self.p2
        return str(p.get("name") or ("Fighter A" if side == 0 else "Fighter B"))

    def corner(self, side):
        """Colour-based name that is always safe to print."""
        return "GREEN" if side == 0 else "BLUE"


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_angle(a, b, t):
    """Shortest-path interpolation, so a spinning limb never whips backwards."""
    d = (b - a + math.pi) % (2 * math.pi) - math.pi
    return a + d * t


def blend_pose(pa, pb, t):
    return [(lerp(a[0], b[0], t), lerp(a[1], b[1], t),
             lerp_angle(a[2], b[2], t)) for a, b in zip(pa, pb)]


class Timeline:
    """Maps output frames (fixed fps) onto the replay's source frames.

    The recorded replay is sampled at `meta.fps` (15 for the demo fixture,
    30 in production). Clips render at a constant `out_fps`; poses are
    linearly interpolated between the two neighbouring source frames so a
    15 fps recording still plays at 30 without judder.
    """

    def __init__(self, replay, start=0, end=None, out_fps=30, tail_s=1.5):
        self.r = replay
        self.out_fps = int(out_fps)
        self.start = max(0.0, float(start))
        end = replay.last_index if end is None else float(end)
        self.end = min(float(replay.last_index), max(self.start + 1.0, end))
        self.src_fps = float(replay.fps or 30)
        self.span_s = (self.end - self.start) / self.src_fps
        self.body_frames = max(1, int(round(self.span_s * self.out_fps)))
        self.tail_frames = max(0, int(round(float(tail_s) * self.out_fps)))
        self.total_frames = self.body_frames + self.tail_frames

    def src_at(self, i):
        """Source frame position (float) for output frame `i`."""
        t = min(max(i, 0), self.body_frames - 1) / float(self.out_fps)
        return min(self.end, self.start + t * self.src_fps)

    def sample(self, i):
        """(f0, f1, alpha, in_tail) for output frame `i`."""
        if i >= self.body_frames:
            return self.end, self.end, 0.0, True
        p = self.src_at(i)
        f0 = int(math.floor(p))
        f1 = min(int(math.ceil(p)), int(self.end))
        return f0, f1, (p - f0) if f1 > f0 else 0.0, False

    def time_of_src(self, src_frame):
        """Seconds into the *clip* at which source frame `sf` is shown."""
        return (float(src_frame) - self.start) / self.src_fps

    def out_index_of_src(self, src_frame):
        return int(round((float(src_frame) - self.start) / self.src_fps
                         * self.out_fps))
