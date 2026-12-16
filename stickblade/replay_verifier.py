"""Offline deterministic replay of stored decisions AND thinking-phase steps.

Never calls providers; deliberately not run on the public API request path.
Same pinned runtime/platform required. Structural checks alone cannot detect
changed actions, invented HP or unrecorded wall-clock-dependent physics.
"""

from copy import deepcopy
import os
import benchmark as B
import config as C


def reconstruct(replay):
    report = B.verify_replay(replay)
    report.update(verification_level="deterministic", deterministic_verified=False)
    if not report["ok"]:
        return report
    meta = replay["meta"]
    actions = meta["action_log"]
    if not actions or not all(
        isinstance(e.get("thinking_steps"), int)
        and 0 < e["thinking_steps"] <= 1_000_000
        and e["thinking_steps"] % C.SUBSTEPS == 0
        for e in actions
    ):
        report.update(
            ok=False,
            error="missing or invalid thinking_steps; legacy logs cannot reconstruct provider timing",
        )
        return report
    if (
        len(replay["frames"]) > 100_000
        or sum(e["thinking_steps"] for e in actions) > 5_000_000
    ):
        report.update(ok=False, error="replay exceeds offline verifier safety limits")
        return report
    from main import Match
    from recorder import ReplayRecorder, RecordingFX

    fps = meta.get("fps", 30)
    if fps not in (30, 60):
        report.update(ok=False, error="unsupported sampling rate")
        return report
    rec = ReplayRecorder(every=60 // fps)
    fx = RecordingFX(rec)
    m = Match(
        "mock:duelist",
        "mock:berserker",
        meta["sharp"],
        fx,
        log_path=os.devnull,
        seed=meta["provenance"]["seed"],
        match_length=meta.get("match_length", "full"),
        max_turns=meta.get("max_turns"),
        weapon=meta.get("weapon", "sword"),
        arena=meta.get("arena", "normal"),
        mode=meta.get("mode", "macro"),
        blindfolded=meta.get("blindfolded", False),
    )
    rec.attach(m)

    def decide(side, state):
        r = deepcopy(actions[m.turn - 1][side])
        r["thought"] = "stored action"
        if "macro_in_joint" in r:
            r["_macro_in_joint"] = r.pop("macro_in_joint")
        return r

    for brain, side, p in ((m.b1, "a", "p1"), (m.b2, "b", "p2")):
        brain.scripted = True
        brain.decide_with_timeout = lambda state, side=side: decide(side, state)
    m.f1.name = meta["p1"]["name"]
    m.f2.name = meta["p2"]["name"]
    target = len(replay["frames"])
    try:
        # Bound work even on inconsistent/malicious input.
        for _ in range(500_000):
            if m.phase == Match.PH_THINK:
                if m.turn > len(actions):
                    break
                wait = actions[m.turn - 1]["thinking_steps"]
                if m._thinking_steps + C.SUBSTEPS < wait:
                    pending = m.pending
                    m.pending = {}
                    m.update(1 / 60, False)
                    m.pending = pending
                else:
                    m.update(1 / 60, False)
            else:
                m.update(1 / 60, False)
            fx.update(1 / 60)
            rec.tick()
            if len(rec.frames) >= target:
                break
        generated = rec.build()
        frames_equal = generated["frames"] == replay["frames"]
        events_equal = generated["events"] == replay.get("events", [])
        report["notes"] = [
            "Structural checks passed",
            "Re-simulated stored decisions and thinking steps without provider calls",
            "Frame/event comparison: "
            + ("identical" if frames_equal and events_equal else "MISMATCH"),
        ]
        report.update(
            ok=frames_equal and events_equal,
            deterministic_verified=frames_equal and events_equal,
            frames_equal=frames_equal,
            events_equal=events_equal,
        )
    finally:
        # Match normally restores global RNG in _finish; also restore it
        # if a truncated input prevents reaching the terminal state.
        if m._prev_random_state is not None:
            import random

            random.setstate(m._prev_random_state)
    return report
