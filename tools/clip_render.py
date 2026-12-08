"""Render a replay into a 9:16 clip (1080x1920) for Reels / Shorts.

Why this is drawn in Python and not in a headless browser: the replay JSON
already contains every pose at every recorded frame, so a clip is a
deterministic re-draw, not a re-simulation. pygame draws frames, raw RGB is
piped into ffmpeg, and the same input always produces the same file. No
provider keys, no physics engine, no browser in CI.

**The framing problem.** The arena is 1280x720 and a fighter is ~130 world
units tall. Fitting the whole arena into a 1080-wide vertical frame makes
fighters ~110 px on a 1920 px canvas — 6% of the picture, unwatchable. So
the camera tracks the action instead: it computes the bounding box of both
fighters each frame and solves a zoom that fills the viewport, clamped so
the view never leaves the arena. Because the sim is turn-based, the camera
re-solves per turn and eases between those targets, which reads as a slow
push-in rather than a locked wide shot.

Layout (1080x1920):
    y    0.. 300   hook: eyebrow, headline
    y  300..1500   arena viewport (hp bars at the top, damage numbers)
    y 1500..1920   turn / weapon / evidence line, brand
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import subprocess
import sys

import pygame

import clip_sfx
from clip_pick import _short, beats, clip_window, headline
from clip_replay import (DARKSET, DRAW_ORDER, HALF, HEAD_R, START_HP,
                         WEAPON_GEO, WIDTHS, Replay, Timeline, blend_pose,
                         hex_rgb, shade)

OUT_W, OUT_H = 1080, 1920
HEADER_H = 300
VIEWPORT_H = 1200
FOOTER_H = OUT_H - HEADER_H - VIEWPORT_H
VIEW_X, VIEW_Y = 0, HEADER_H

BG_TOP = (16, 18, 26)
BG_BOT = (38, 42, 58)
FLOOR = (52, 56, 74)
FLOOR_LINE = (74, 80, 104)
TEXT = (232, 234, 244)
MUTED = (150, 154, 172)
FAINT = (110, 116, 140)
ACCENT = (255, 70, 70)
GOLD = (212, 175, 96)

CAM_PAD = 58.0          # world units of breathing room around the fighters
CAM_S_MIN, CAM_S_MAX = 1.05, 5.60
CAM_GROUND_MARGIN = 120  # px of floor kept visible under the fighters
CAM_GROUND_FRAC = 0.86   # where the floor line sits in the viewport
CAM_MAX_SPREAD = 330.0   # world units; wider than this and we follow one fighter
CAM_TAU = 0.20          # seconds to close 63% of the distance to a target

_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "C:/Windows/Fonts/arial.ttf",
)
_FONTS = {}


# ------------------------------------------------------------------ text
def _font_path():
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


_READY = False


def _init():
    """Start pygame once, headless.

    Deliberately never paired with `pygame.quit()`: the font cache below
    holds Font objects, and a Font used after quit/re-init segfaults the
    interpreter. One process, one init.
    """
    global _READY
    if _READY:
        return
    pygame.init()
    pygame.display.set_mode((1, 1), pygame.HIDDEN)
    _READY = True


def font(size, bold=False):
    key = (int(size), bool(bold))
    if key not in _FONTS:
        path = _font_path()
        f = pygame.font.Font(path, int(size)) if path else pygame.font.Font(None, int(size))
        if bold:
            f.set_bold(True)
        _FONTS[key] = f
    return _FONTS[key]


def wrap(text, fnt, max_w):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if fnt.size(trial)[0] <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def draw_text(surf, text, fnt, colour, pos, anchor="topleft", alpha=255):
    img = fnt.render(str(text), True, colour)
    if alpha < 255:
        img.set_alpha(alpha)
    rect = img.get_rect(**{anchor: pos})
    surf.blit(img, rect)
    return rect


def fit_headline(text, max_w, max_h, sizes=(84, 76, 68, 60, 54, 48, 44, 40)):
    """Largest size whose wrapping fits the header box."""
    for size in sizes:
        fnt = font(size, bold=True)
        lines = wrap(text, fnt, max_w)
        if len(lines) <= 2 and len(lines) * (size + 8) <= max_h:
            return fnt, lines
    fnt = font(sizes[-1], bold=True)
    return fnt, wrap(text, fnt, max_w)[:2]


def rr(surf, colour, rect, radius=10, width=0):
    pygame.draw.rect(surf, colour, rect, width=width, border_radius=radius)


# ---------------------------------------------------------------- camera
def solve_camera(bbox, world_w, world_h, vw, vh, pad=CAM_PAD,
                 s_min=CAM_S_MIN, s_max=CAM_S_MAX,
                 ground_y=None, ground_frac=CAM_GROUND_FRAC):
    """Pure: content bounding box -> (centre_x, centre_y, scale).

    Scale is chosen so the padded content box fills the viewport, then
    clamped. The centre follows the content but is pulled back inside the
    arena so the frame never shows空 outside the world.
    """
    x0, y0, x1, y1 = bbox
    bw = max(1.0, (x1 - x0) + 2 * pad)
    bh = max(1.0, (y1 - y0) + 2 * pad)
    s = min(vw / bw, vh / bh)
    s = max(s_min, min(s_max, s))

    cx = (x0 + x1) / 2.0
    half_w, half_h = vw / (2.0 * s), vh / (2.0 * s)

    if 2 * half_w >= world_w:
        cx = world_w / 2.0
    else:
        cx = min(max(cx, half_w), world_w - half_w)
    if ground_y is not None:
        # Anchor the floor line to a fixed fraction of the viewport and let
        # the zoom happen *around* it. Centring on the fighters' centroid
        # instead leaves a dead band under the headlines whenever the two
        # are far apart (the zoom is width-limited, so the frame is always
        # taller than the action).
        cy = float(ground_y) + (ground_frac - 0.5) * vh / s
    else:
        cy = (y0 + y1) / 2.0
        cy = min(max(cy, half_h), world_h - half_h) if 2 * half_h < world_h \
            else world_h / 2.0
    return cx, cy, s


def content_bbox(pose_a, pose_b):
    xs = [p[0] for p in pose_a] + [p[0] for p in pose_b]
    ys = [p[1] for p in pose_a] + [p[1] for p in pose_b]
    return min(xs), min(ys), max(xs), max(ys)


class Camera:
    def __init__(self, world_w, world_h, vw, vh, ground_y=None):
        self.world_w, self.world_h, self.vw, self.vh = world_w, world_h, vw, vh
        self.ground_y = ground_y
        self.cx = world_w / 2.0
        self.cy = world_h / 2.0
        self.s = 1.5
        self._initialised = False

    def update(self, bbox, dt):
        tcx, tcy, ts = solve_camera(bbox, self.world_w, self.world_h,
                                    self.vw, self.vh, ground_y=self.ground_y)
        if not self._initialised:
            self.cx, self.cy, self.s, self._initialised = tcx, tcy, ts, True
            return
        k = 1.0 - math.exp(-dt / CAM_TAU)
        self.cx += (tcx - self.cx) * k
        self.cy += (tcy - self.cy) * k
        self.s += (ts - self.s) * k

    def to_screen(self, x, y):
        sx = VIEW_X + self.vw / 2.0 + (x - self.cx) * self.s
        sy = VIEW_Y + self.vh / 2.0 - (y - self.cy) * self.s
        return sx, sy


# ----------------------------------------------------------- static layers
def _gradient(w, h, top, bottom):
    surf = pygame.Surface((w, h)).convert()
    for y in range(h):
        t = y / max(1, h - 1)
        surf.fill((int(top[0] + (bottom[0] - top[0]) * t),
                   int(top[1] + (bottom[1] - top[1]) * t),
                   int(top[2] + (bottom[2] - top[2]) * t)),
                  pygame.Rect(0, y, w, 1))
    return surf


_BG = None


def background():
    global _BG
    if _BG is None:
        _BG = _gradient(OUT_W, OUT_H, BG_TOP, BG_BOT)
    return _BG


def draw_arena_background(surf, r, cam):
    """Floor + light pool, drawn with the camera so they move with the action."""
    floor_pts = [cam.to_screen(0, r.floor_y), cam.to_screen(r.width, r.floor_y)]
    fy = floor_pts[0][1]
    top = int(max(VIEW_Y, min(VIEW_Y + VIEWPORT_H, fy)))
    if fy < VIEW_Y + VIEWPORT_H:
        pygame.draw.rect(surf, FLOOR,
                         pygame.Rect(VIEW_X, top, OUT_W, VIEW_Y + VIEWPORT_H - top))
        pygame.draw.line(surf, FLOOR_LINE, (VIEW_X, fy), (VIEW_X + OUT_W, fy),
                         max(2, int(3 * cam.s)))
        # floor hatching, like the player
        step = 64 * cam.s
        x = VIEW_X - step
        while x < VIEW_X + OUT_W + step:
            x0 = x
            pygame.draw.line(surf, (46, 50, 66),
                             (x0, fy + 8 * cam.s), (x0 - 30 * cam.s, VIEW_Y + VIEWPORT_H),
                             max(1, int(2 * cam.s)))
            x += step
        pool = pygame.Surface((OUT_W, VIEWPORT_H), pygame.SRCALPHA)
        pygame.draw.ellipse(pool, (255, 255, 255, 12),
                            pygame.Rect(OUT_W // 2 - 430, int(fy - VIEW_Y) - 120,
                                        860, 280))
        surf.blit(pool, (VIEW_X, VIEW_Y))


# ---------------------------------------------------------------- fighter
def _capsule(surf, p, q, w, colour):
    w = max(2, int(round(w)))
    pygame.draw.line(surf, colour, p, q, w)
    rad = max(1, w // 2)
    pygame.draw.circle(surf, colour, (int(p[0]), int(p[1])), rad)
    pygame.draw.circle(surf, colour, (int(q[0]), int(q[1])), rad)


def draw_fighter(surf, r, cam, pose, side, dead):
    col = r.cols[side]
    dark = r.darks[side]
    if dead:
        col, dark = shade(col, 0.45), shade(dark, 0.45)
    s = cam.s

    body_names = ["torso", "head", "uarm", "farm", "off_uarm", "off_farm",
                  "thigh_f", "shin_f", "thigh_b", "shin_b", "sword"]
    for bi in DRAW_ORDER:
        nm = body_names[bi]
        b = pose[bi]
        h = HALF[nm]
        p = cam.to_screen(*r.local(b, 0, h))
        q = cam.to_screen(*r.local(b, 0, -h))
        _capsule(surf, p, q, WIDTHS[nm] * s, dark if nm in DARKSET else col)

    head = pose[1]
    hx, hy = cam.to_screen(*r.local(head, 0, 0))
    pygame.draw.circle(surf, col, (int(hx), int(hy)), max(3, int(HEAD_R * s)))
    if not dead:
        ex, ey = cam.to_screen(*r.local(head, 5.5 * (1 if head[2] >= 0 else -1), 2))
        pygame.draw.circle(surf, (15, 16, 22), (int(ex), int(ey)), max(1, int(2 * s)))


def draw_weapon(surf, r, cam, pose, side, arrows=()):
    s = cam.s
    sharp = set(r.sharp)
    b = pose[10]

    if r.weapon == "bow":
        _draw_bow(surf, r, cam, pose, side, arrows)
        return
    if r.weapon == "flail":
        _draw_flail(surf, r, cam, pose, sharp)
        return

    geo = WEAPON_GEO.get(r.weapon, WEAPON_GEO["sword"])
    span = geo["tip"] - geo["handle"]
    tip_y = geo["handle"] + geo["tipFrac"] * span
    _capsule(surf, cam.to_screen(*r.local(b, 0, 0)),
             cam.to_screen(*r.local(b, 0, geo["tip"])),
             geo["w"] * s, (214, 218, 230))

    if r.weapon == "spear":
        if "shaft" in sharp:
            _capsule(surf, cam.to_screen(*r.local(b, 0, 6)),
                     cam.to_screen(*r.local(b, 0, tip_y)), 3 * s, ACCENT)
        if "tip" in sharp:
            _capsule(surf, cam.to_screen(*r.local(b, 0, tip_y)),
                     cam.to_screen(*r.local(b, 0, geo["tip"])), 6 * s, ACCENT)
        px, py = cam.to_screen(*r.local(b, 0, geo["pommel"]))
        pygame.draw.circle(surf, ACCENT if "butt" in sharp else (169, 128, 80),
                           (int(px), int(py)), max(2, int(5 * s)))
        return

    facing = 1 if (pose[0][0] - b[0]) >= 0 else -1
    if "edge" in sharp:
        _capsule(surf, cam.to_screen(*r.local(b, facing * 2.4, 2)),
                 cam.to_screen(*r.local(b, facing * 2.4, tip_y)), 2 * s, ACCENT)
    if "back_edge" in sharp:
        _capsule(surf, cam.to_screen(*r.local(b, -facing * 2.4, 2)),
                 cam.to_screen(*r.local(b, -facing * 2.4, tip_y)), 2 * s, ACCENT)
    if "tip" in sharp:
        _capsule(surf, cam.to_screen(*r.local(b, 0, tip_y)),
                 cam.to_screen(*r.local(b, 0, geo["tip"])), geo["w"] * s, ACCENT)
    if geo["hilt"]:
        _capsule(surf, cam.to_screen(*r.local(b, -9, -2)),
                 cam.to_screen(*r.local(b, 9, -2)), 4 * s, GOLD)
        _capsule(surf, cam.to_screen(*r.local(b, 0, -3)),
                 cam.to_screen(*r.local(b, 0, geo["handle"])), 6 * s, (96, 70, 46))
        px, py = cam.to_screen(*r.local(b, 0, geo["pommel"]))
        pygame.draw.circle(surf, ACCENT if "pommel" in sharp else GOLD,
                           (int(px), int(py)), max(2, int(5 * s)))


def _draw_flail(surf, r, cam, pose, sharp):
    s = cam.s
    hb = pose[10]
    _capsule(surf, cam.to_screen(*r.local(hb, 0, -8)),
             cam.to_screen(*r.local(hb, 0, 26)), 6 * s,
             ACCENT if "handle" in sharp else (96, 70, 46))
    chain_col = ACCENT if "chain" in sharp else (160, 164, 178)
    for i in range(3):
        lb = pose[11 + i]
        _capsule(surf, cam.to_screen(*r.local(lb, 0, 0)),
                 cam.to_screen(*r.local(lb, 0, 9)), 3 * s, chain_col)
    ball = pose[14]
    bx, by = cam.to_screen(*r.local(ball, 0, 0))
    rad = 10 * s
    pygame.draw.circle(surf, (120, 124, 138), (int(bx), int(by)), int(rad))
    spikes = 8 if "spikes" in sharp else 0
    col = ACCENT if ("ball" in sharp or spikes) else (150, 154, 170)
    for k in range(spikes):
        a = k * 2 * math.pi / spikes
        pygame.draw.line(surf, col, (bx, by),
                         (bx + math.cos(a) * rad * 1.7, by + math.sin(a) * rad * 1.7),
                         max(1, int(2 * s)))
    if "ball" in sharp:
        pygame.draw.circle(surf, ACCENT, (int(bx), int(by)), int(rad * 0.55))


def _draw_bow(surf, r, cam, pose, side, arrows):
    s = cam.s
    b = pose[10]
    sharp = set(r.sharp)
    col = ACCENT if "bow_limb" in sharp else (150, 110, 60)
    top = cam.to_screen(*r.local(b, 0, 20))
    bot = cam.to_screen(*r.local(b, 0, -20))
    mid = cam.to_screen(*r.local(b, 11, 0))
    pygame.draw.lines(surf, col, False, [top, mid, bot], max(2, int(4 * s)))
    _capsule(surf, top, bot, max(1, int(1.6 * s)), (220, 224, 236))
    for ax, ay, aa in arrows:
        head = (ax + math.cos(aa) * 24, ay + math.sin(aa) * 24)
        _capsule(surf, cam.to_screen(ax, ay), cam.to_screen(*head),
                 max(1, int(2 * s)),
                 ACCENT if "arrowhead" in sharp else (200, 204, 216))


# ------------------------------------------------------------------ hud
def fighter_label(r, side, names=None):
    """Model name when the match has been revealed, corner label otherwise."""
    if names and names.get(side):
        return _short(names[side])
    return r.label(side).upper()


def draw_hp_bars(surf, r, hp1, hp2, turn, names=None):
    y = VIEW_Y + 22
    bar_w, bar_h = 360, 22

    def bar(x, hp, colour, right):
        rr(surf, (60, 24, 28), pygame.Rect(x, y, bar_w, bar_h), 8)
        w = int(bar_w * max(0.0, hp) / START_HP)
        if w > 0:
            c = colour if hp > 35 else (235, 80, 70)
            rr(surf, c, pygame.Rect(x + bar_w - w if right else x, y, w, bar_h), 8)
        rr(surf, (20, 22, 30), pygame.Rect(x, y, bar_w, bar_h), 8, width=2)
        draw_text(surf, f"{hp:g}", font(24, True), TEXT,
                  (x + bar_w + 12, y + bar_h // 2) if not right
                  else (x - 12, y + bar_h // 2),
                  anchor="midleft" if not right else "midright")

    bar(36, hp1, r.cols[0], False)
    bar(OUT_W - 36 - bar_w, hp2, r.cols[1], True)

    draw_text(surf, str(turn), font(46, True), TEXT, (OUT_W // 2, y + 4), anchor="midtop")
    draw_text(surf, "TURN", font(18, True), MUTED, (OUT_W // 2, y + 54), anchor="midtop")

    names_y = y + bar_h + 34
    draw_text(surf, fighter_label(r, 0, names)[:26], font(20, True), r.cols[0],
              (36, names_y), anchor="topleft")
    draw_text(surf, fighter_label(r, 1, names)[:26], font(20, True), r.cols[1],
              (OUT_W - 36, names_y), anchor="topright")


def _action_line(side_entry):
    """{'action': 'lunge', 'footwork': 'advance'} -> 'LUNGE · ADVANCE'."""
    bits = [str(side_entry.get(k) or "").replace("_", " ").upper()
            for k in ("action", "footwork")]
    return " · ".join(b for b in bits if b)


def draw_turn_actions(surf, r, turn, t_now, t_turn_start):
    """The dead space under the headlines, used for something true.

    A 1080x1920 frame cannot fill its height when two fighters stand ~250
    world units apart — the zoom is width-limited and the sky is empty, so
    the space earns its keep by showing the decisions that turn produced.
    """
    acts = r.actions(turn)
    la, lb = _action_line(acts["a"]), _action_line(acts["b"])
    if not (la or lb):
        return
    fade = min(1.0, max(0.0, (t_now - t_turn_start) / 0.22))
    alpha = int(215 * fade)
    y = VIEW_Y + 132
    draw_text(surf, la or "—", font(27, True), r.cols[0], (36, y),
              anchor="topleft", alpha=alpha)
    draw_text(surf, lb or "—", font(27, True), r.cols[1], (OUT_W - 36, y),
              anchor="topright", alpha=alpha)
    draw_text(surf, "DECISION", font(18, True), FAINT, (OUT_W // 2, y + 4),
              anchor="midtop", alpha=int(alpha * 0.8))


def draw_damage_numbers(surf, r, cam, t_now):
    """Floating damage text for hits that happened in the last 0.8 s."""
    for e in r.events:
        if e.get("k") != "hit":
            continue
        age = t_now - (float(e.get("f", 0)) - 0) / float(r.fps or 30)
        if not (0.0 <= age <= 0.8):
            continue
        d = float(e.get("d") or 0)
        if d <= 0:
            continue
        x, y = cam.to_screen(float(e.get("x", 0)), float(e.get("y", 0)))
        y -= age * 110
        alpha = int(255 * (1.0 - age / 0.8))
        lethal = int(e.get("l") or 0)
        txt = "KO" if lethal else f"{d:g}"
        fnt = font(52 if lethal else 34, True)
        draw_text(surf, txt, fnt, ACCENT if (lethal or int(e.get("s") or 0)) else TEXT,
                  (x, y), anchor="center", alpha=alpha)


# ---------------------------------------------------------------- header
def draw_header(surf, r, hook, eyebrow="STICKBLADE ARENA · RAGDOLL DUEL"):
    draw_text(surf, eyebrow, font(22, True), FAINT, (OUT_W // 2, 44), anchor="midtop")
    fnt, lines = fit_headline(hook, OUT_W - 110, 210)
    y = 88
    for line in lines:
        draw_text(surf, line, fnt, TEXT, (OUT_W // 2, y), anchor="midtop")
        y += fnt.get_linesize()
    pygame.draw.line(surf, ACCENT, (OUT_W // 2 - 40, y + 16), (OUT_W // 2 + 40, y + 16), 4)


# ---------------------------------------------------------------- footer
def draw_footer(surf, r, b, turn_total, hook=None):
    y = VIEW_Y + VIEWPORT_H + 26
    sharp = " + ".join(z.replace("_", " ").upper() for z in r.sharp) or "NONE"
    best = float((b["best_hit"] or {}).get("d") or 0)
    prov = r.provenance()

    draw_text(surf, f"{r.weapon.upper()} · SHARP: {sharp} · {turn_total} TURNS",
              font(26, True), MUTED, (OUT_W // 2, y), anchor="midtop")
    draw_text(surf, f"BEST HIT {best:g} DMG · WINNER'S LOWEST HP "
                    f"{b['near_death']['hp']:g}",
              font(30, True), TEXT, (OUT_W // 2, y + 42), anchor="midtop")
    pygame.draw.line(surf, (70, 76, 98), (54, y + 100), (OUT_W - 54, y + 100), 2)
    draw_text(surf, f"spec {prov.get('spec_fingerprint', '?')} · "
                    f"seed {prov.get('seed', '?')} · physics {prov.get('physics_version', '?')}",
              font(21), FAINT, (OUT_W // 2, y + 118), anchor="midtop")
    draw_text(surf, "SIMULATED FIGHT — NOT A CLAIM ABOUT REAL-WORLD MODEL ABILITY",
              font(20, True), (120, 126, 150), (OUT_W // 2, y + 152), anchor="midtop")
    draw_text(surf, "STICKBLADE ARENA", font(24, True), (200, 204, 220),
              (OUT_W // 2, OUT_H - 54), anchor="midtop")


def draw_winner_card(surf, r, b, alpha, names=None):
    if alpha <= 0:
        return
    panel = pygame.Surface((OUT_W, VIEWPORT_H), pygame.SRCALPHA)
    panel.fill((10, 12, 18, int(210 * alpha)))
    surf.blit(panel, (VIEW_X, VIEW_Y))
    side = b["winner_side"]
    who = fighter_label(r, side, names) if side is not None else "NOBODY"
    colour = r.cols[side] if side is not None else TEXT
    draw_text(surf, "WINNER", font(28, True), MUTED,
              (OUT_W // 2, VIEW_Y + 300), anchor="midtop", alpha=int(255 * alpha))
    fnt, lines = fit_headline(who, OUT_W - 140, 240, sizes=(78, 70, 62, 54, 46))
    y = VIEW_Y + 348
    for line in lines:
        draw_text(surf, line, fnt, colour, (OUT_W // 2, y), anchor="midtop",
                  alpha=int(255 * alpha))
        y += fnt.get_linesize()
    method = (r.meta.get("result") or {}).get("method", "")
    draw_text(surf, f"{b['turn']} TURNS · {str(method).replace('_', ' ').upper()}",
              font(30, True), TEXT, (OUT_W // 2, y + 26), anchor="midtop",
              alpha=int(255 * alpha))


# ---------------------------------------------------------------- frames
def _camera_target(pose_a, cam, tail, b):
    """Bounding box the camera should frame on this frame.

    Both fighters when they are close enough to frame legibly; otherwise the
    one nearest the current camera — at 1080 px wide, two fighters 400+ world
    units apart can only be framed by zooming out until each is a ~110 px
    stick figure in a mostly empty frame. Following one of them (and letting
    the other leave frame until they close in) is what a fight camera does.
    On the end card the winner gets a hero shot.
    """
    if tail:
        side = b["winner_side"] or 0
        return content_bbox(pose_a[side], pose_a[side])
    x0, y0, x1, y1 = content_bbox(pose_a[0], pose_a[1])
    if x1 - x0 <= CAM_MAX_SPREAD:
        return x0, y0, x1, y1
    near = 0 if abs(pose_a[0][0][0] - cam.cx) <= abs(pose_a[1][0][0] - cam.cx) else 1
    return content_bbox(pose_a[near], pose_a[near])


def frame_state(r, timeline, i):
    f0, f1, alpha, tail = timeline.sample(i)
    pose_a = [blend_pose(r.pose(f0, 0), r.pose(f1, 0), alpha),
              blend_pose(r.pose(f0, 1), r.pose(f1, 1), alpha)]
    return f0, f1, alpha, tail, pose_a


def _turn_start(r, timeline, f0):
    """Clip time at which the current turn began (for the fade-in)."""
    t = timeline.time_of_src(f0)
    for back in range(int(f0), -1, -1):
        if r.turn(back) < r.turn(f0):
            return max(0.0, timeline.time_of_src(back + 1))
    return max(0.0, t - 1.0)


def render_frame(surf, r, timeline, i, cam, b, hook, names=None):
    f0, f1, alpha, tail, pose_a = frame_state(r, timeline, i)
    hp1, hp2 = r.hp(f0 if alpha < 0.5 else f1)
    turn = r.turn(f0 if alpha < 0.5 else f1)
    t_now = i / float(timeline.out_fps)

    surf.blit(background(), (0, 0))

    cam.update(_camera_target(pose_a, cam, tail, b), 1.0 / timeline.out_fps)

    surf.set_clip(pygame.Rect(VIEW_X, VIEW_Y, OUT_W, VIEWPORT_H))
    draw_arena_background(surf, r, cam)
    hps = (hp1, hp2)
    for side in (1, 0):                      # back fighter first
        draw_fighter(surf, r, cam, pose_a[side], side, hps[side] <= 0)
        draw_weapon(surf, r, cam, pose_a[side], side,
                    r.arrows(f0, side) if r.weapon == "bow" else ())
    draw_damage_numbers(surf, r, cam, t_now)
    surf.set_clip(None)

    draw_header(surf, r, hook)
    draw_turn_actions(surf, r, turn, t_now, _turn_start(r, timeline, f0))

    if tail:
        tail_t = (i - timeline.body_frames) / float(timeline.out_fps)
        draw_winner_card(surf, r, b, min(1.0, tail_t / 0.35), names)

    # HUD goes on top of the card: the HP totals and the turn counter stay
    # readable on the last frame, which is the frame people screenshot.
    draw_hp_bars(surf, r, max(0.0, hp1), max(0.0, hp2), turn, names)
    draw_footer(surf, r, b, b["turn"])
    return surf


# ------------------------------------------------------------- encoding
def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def render(replay_path, out_path=None, seconds=18.0, out_fps=30, hook=None,
           frames_dir=None, audio=True, start=None, end=None, tail_s=1.6,
           verbose=True, names=None):
    """Render one clip. Returns a dict describing what was written."""
    r = Replay.load(replay_path)
    b = beats(r)
    s0, s1 = (start, end) if start is not None else clip_window(r, b, seconds)
    tl = Timeline(r, start=s0, end=s1, out_fps=out_fps, tail_s=tail_s)
    hook = hook or headline(r, b)

    _init()
    surf = pygame.Surface((OUT_W, OUT_H))
    cam = Camera(r.width, r.height, OUT_W, VIEWPORT_H, ground_y=r.floor_y)

    result = {"frames": tl.total_frames, "fps": out_fps,
              "hook": hook, "window": (s0, s1),
              "duration_s": round(tl.total_frames / float(out_fps), 2)}

    if frames_dir:
        os.makedirs(frames_dir, exist_ok=True)
        for i in range(tl.total_frames):
            render_frame(surf, r, tl, i, cam, b, hook, names)
            pygame.image.save(surf, os.path.join(frames_dir, f"{i:05d}.png"))
            if verbose and i % 30 == 0:
                print(f"  frame {i}/{tl.total_frames}", file=sys.stderr)
        result["frames_dir"] = frames_dir
        return result

    audio_path = None
    if audio:
        track, sr = clip_sfx.build_track(r, tl, out_fps=out_fps)
        audio_path = str(out_path) + ".wav"
        clip_sfx.write_wav(audio_path, track, sr)
        result["audio"] = audio_path

    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("ffmpeg not found — use --frames-only instead")
    tmp_video = str(out_path) + ".video.mp4"
    cmd = [exe, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{OUT_W}x{OUT_H}", "-r", str(out_fps), "-i", "-",
           "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "21",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp_video]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(tl.total_frames):
            render_frame(surf, r, tl, i, cam, b, hook, names)
            proc.stdin.write(pygame.image.tostring(surf, "RGB"))
            if verbose and i and i % 60 == 0:
                print(f"  frame {i}/{tl.total_frames}", file=sys.stderr)
    finally:
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg failed while writing video")

    final = str(out_path)
    if audio_path:
        mux = [exe, "-y", "-loglevel", "error", "-i", tmp_video, "-i", audio_path,
               "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", final]
        if subprocess.call(mux) != 0:
            raise RuntimeError("ffmpeg failed while muxing audio")
        os.remove(tmp_video)
        os.remove(audio_path)
    else:
        os.replace(tmp_video, final)

    result["output"] = final
    result["bytes"] = os.path.getsize(final)
    return result


def still(replay_path, out_png, seconds=18.0, out_fps=30, hook=None,
          start=None, end=None, at=0.55, names=None):
    """Render a single frame (default: 55% through the action) to a PNG."""
    r = Replay.load(replay_path)
    b = beats(r)
    s0, s1 = (start, end) if start is not None else clip_window(r, b, seconds)
    tl = Timeline(r, start=s0, end=s1, out_fps=out_fps, tail_s=0.0)
    hook = hook or headline(r, b)

    _init()
    surf = pygame.Surface((OUT_W, OUT_H))
    cam = Camera(r.width, r.height, OUT_W, VIEWPORT_H, ground_y=r.floor_y)
    target = max(1, int(tl.total_frames * at))
    for i in range(target + 1):          # warm the camera up to `target`
        render_frame(surf, r, tl, i, cam, b, hook, names)
    pygame.image.save(surf, out_png)
    return f"wrote {out_png} (frame {target}/{tl.total_frames})"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Render a replay to a 9:16 clip.")
    ap.add_argument("replay", help="replay JSON path")
    ap.add_argument("--out", default="clip.mp4", help="output MP4 (default clip.mp4)")
    ap.add_argument("--seconds", type=float, default=18.0,
                    help="clip length window before the end card (default 18)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--hook", default=None, help="override the generated headline")
    ap.add_argument("--start", type=float, default=None, help="source frame start")
    ap.add_argument("--end", type=float, default=None, help="source frame end")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--frames-only", metavar="DIR", default=None,
                    help="write PNG frames instead of encoding video")
    ap.add_argument("--still", metavar="PNG", default=None,
                    help="render one mid-action frame to PNG and exit")
    a = ap.parse_args(argv)

    if a.still:
        print(still(a.replay, a.still, seconds=a.seconds, out_fps=a.fps,
                    hook=a.hook, start=a.start, end=a.end))
        return 0
    res = render(a.replay, out_path=a.out, seconds=a.seconds, out_fps=a.fps,
                 hook=a.hook, frames_dir=a.frames_only, audio=not a.no_audio,
                 start=a.start, end=a.end)
    print(f"hook:   {res['hook']}")
    print(f"frames: {res['frames']} @ {res['fps']} fps  ({res['duration_s']} s)")
    if res.get("output"):
        print(f"wrote:  {res['output']}  ({res['bytes'] / 1e6:.1f} MB)")
    if res.get("frames_dir"):
        print(f"wrote:  {res['frames_dir']}/ ({res['frames']} PNGs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
