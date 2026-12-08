"""Synthesised sound for clips — no audio assets, no licensing.

Instagram/Reels APIs cannot attach a platform audio track, and shipping a
music bed means shipping a licence. So the clip's soundtrack is built from
the replay's own event stream: every `hit`/`clash` event has a frame index
and a damage value, we synthesise a clang at that moment, and the result is
a track that *is* the fight. This mirrors `stickblade-web/public/player.js`
(`tone`/`noiseBurst`/`sfxHit`/`sfxLethal`/`sfxWin`), so a clip sounds like
the arena instead of like a different product.

Everything is deterministic for a given match id: the noise generator is
seeded from it, so re-rendering a clip produces byte-identical audio.
"""
from __future__ import annotations

import hashlib
import wave

import numpy as np

SR = 48000
TAIL_S = 0.05        # tiny release so a clipped burst never clicks


def _rng(match_id=""):
    seed = int.from_bytes(hashlib.sha1(str(match_id).encode()).digest()[:8], "big")
    return np.random.default_rng(seed)


def _env(n, attack=0.002):
    """Exponential decay with a short attack ramp (avoids the DC click)."""
    a = max(1, int(attack * SR))
    env = np.exp(-np.linspace(0.0, 1.0, n) * 5.0)
    env[:a] *= np.linspace(0.0, 1.0, a)
    return env


def _wave(kind, phase):
    if kind == "square":
        return np.sign(np.sin(phase))
    if kind == "sawtooth":
        return 2.0 * (phase / (2 * np.pi) % 1.0) - 1.0
    if kind == "triangle":
        return 2.0 * np.abs(2.0 * (phase / (2 * np.pi) % 1.0) - 1.0) - 1.0
    return np.sin(phase)


def tone(freq, dur, kind="sine", vol=0.18, sweep_to=None):
    """One oscillator with an exponential pitch sweep and gain decay."""
    n = max(1, int(dur * SR))
    t = np.arange(n) / SR
    if sweep_to is not None:
        # exponential frequency ramp, sampled then integrated into phase
        f = np.geomspace(max(20.0, float(freq)), max(20.0, float(sweep_to)), n)
    else:
        f = np.full(n, float(freq))
    phase = 2 * np.pi * np.cumsum(f) / SR
    return (_wave(kind, phase) * _env(n) * float(vol)).astype(np.float32)


def noise_burst(dur=0.07, vol=0.12, lp=2400.0, rng=None):
    """White noise through a one-pole lowpass, with a linear fade-out."""
    rng = rng or _rng()
    n = max(1, int(dur * SR))
    x = rng.uniform(-1.0, 1.0, n).astype(np.float32)
    a = float(np.clip(2 * np.pi * lp / SR, 0.0, 1.0))       # one-pole coefficient
    y = np.empty_like(x)
    acc = 0.0
    for i in range(n):
        acc += a * (x[i] - acc)
        y[i] = acc
    fade = 1.0 - np.linspace(0.0, 1.0, n)
    return (y * fade * float(vol) * 3.0).astype(np.float32)


# ------------------------------------------------------------- one-shots
def clash(rng=None):
    return _mix([tone(1850, 0.10, "square", 0.10, 600),
                 noise_burst(0.06, 0.10, 5000, rng)])


def hit(dmg=10.0, sharp=False, rng=None):
    """Wet strike for a sharp-zone hit, blunt thud otherwise."""
    if sharp:
        parts = [tone(420, 0.16, "sawtooth", 0.16, 110),
                 noise_burst(0.10, 0.18, 1600, rng)]
    else:
        parts = [tone(110, 0.18, "sine", 0.20, 55),
                 noise_burst(0.05, 0.10, 700, rng)]
    # louder for bigger damage, but never more than +50%
    gain = 1.0 + min(0.5, float(dmg) / 60.0)
    return _mix(parts) * gain


def lethal(rng=None):
    return _mix([tone(880, 0.18, "triangle", 0.18, 440),
                 tone(1320, 0.30, "triangle", 0.10, 660),
                 tone(55, 0.45, "sine", 0.22, 30)])


def arrow(rng=None):
    return _mix([noise_burst(0.18, 0.08, 4000, rng),
                 tone(1400, 0.18, "sine", 0.04, 700)])


def win(rng=None):
    """Four-note stinger, same intervals as the player's sfxWin()."""
    parts = []
    for i, f in enumerate((523.25, 659.25, 783.99, 1046.5)):
        note = tone(f, 0.22, "triangle", 0.14)
        parts.append((i * 0.11, note))
    return parts


def _mix(parts):
    """Sum same-length-or-not arrays into one, left-aligned."""
    n = max(len(p) for p in parts)
    out = np.zeros(n, dtype=np.float32)
    for p in parts:
        out[:len(p)] += p
    return out


def _place(track, sample, at_sample):
    if at_sample < 0:
        sample = sample[-at_sample:]
        at_sample = 0
    end = min(len(track), at_sample + len(sample))
    if end <= at_sample:
        return
    track[at_sample:end] += sample[:end - at_sample]


# --------------------------------------------------------------- the track
def build_track(replay, timeline, out_fps=30, sr=SR, ambience=0.010):
    """Render the whole clip's audio: event clangs + win stinger.

    `timeline` maps source frames to clip time (see clip_replay.Timeline),
    so the audio lines up with the picture without re-deriving the trim.
    """
    rng = _rng(replay.match_id)
    n = max(1, int(round(timeline.total_frames / float(out_fps) * sr)))
    track = np.zeros(n, dtype=np.float32)

    if ambience > 0:
        # Barely-there room hum so the gaps aren't dead air.
        t = np.arange(n) / sr
        hum = (np.sin(2 * np.pi * 55.0 * t) * 0.6
               + np.sin(2 * np.pi * 82.5 * t) * 0.4)
        track += (hum * ambience).astype(np.float32)

    for e in replay.events:
        t_s = timeline.time_of_src(float(e.get("f", 0)))
        if t_s < 0:
            continue
        at = int(round(t_s * sr))
        kind = e.get("k")
        if kind == "clash":
            _place(track, clash(rng), at)
        elif kind == "hit":
            _place(track, hit(e.get("d", 0), bool(int(e.get("s") or 0)), rng), at)
            if int(e.get("l") or 0):
                _place(track, lethal(rng) * 0.9, at)
        elif kind == "arrow":
            _place(track, arrow(rng), at)

    # Stinger as the winner card comes up.
    at_win = int(round(timeline.body_frames / float(out_fps) * sr))
    for offset, note in win(rng):
        _place(track, note, at_win + int(offset * sr))

    peak = float(np.max(np.abs(track))) if len(track) else 0.0
    if peak > 0.9:
        track *= 0.9 / peak
    return track, sr


def write_wav(path, samples, sr=SR):
    """Write mono 16-bit PCM — every encoder accepts it, no extra deps."""
    data = np.clip(samples, -1.0, 1.0)
    pcm = (data * 32767.0).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm)
    return path


def silence(seconds, sr=SR):
    return np.zeros(max(1, int(seconds * sr)), dtype=np.float32)
