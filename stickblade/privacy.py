"""Public blind-match boundary. Full research records stay in storage.

Blindness is per match (one globally idempotent vote), not per visitor.
Never send provider-generated prose or identity-bearing telemetry before
reveal; denylists cannot catch a model introducing itself in free text.
"""

from copy import deepcopy


def is_released(row):
    return bool(row) and (not row.get("blind", True) or bool(row.get("voted")))


def public_replay(replay, row):
    if is_released(row):
        return replay
    meta = replay.get("meta") or {}
    allowed = (
        "width",
        "height",
        "floor_y",
        "fps",
        "sharp",
        "weapon",
        "arena",
        "fallback_turns",
        "total_turns",
        "match_length",
        "max_turns",
        "mode",
        "blindfolded",
    )
    out = {
        "v": replay.get("v", 2),
        "meta": {k: deepcopy(meta[k]) for k in allowed if k in meta},
        "frames": deepcopy(replay.get("frames", [])),
    }
    # Geometry/events use machine-owned schemas. Names are replaced from
    # canonical canvas sides; unknown fields and all prose are discarded.
    for key, name in (("p1", "Fighter A"), ("p2", "Fighter B")):
        p = meta.get(key) or {}
        out["meta"][key] = {
            "name": name,
            **{k: p[k] for k in ("color", "dark", "facing") if k in p},
        }
    out["meta"]["action_log"] = [
        {
            "turn": e.get("turn"),
            "thinking_steps": e.get("thinking_steps"),
            **{
                side: {
                    k: v
                    for k, v in (e.get(side) or {}).items()
                    if k in ("action", "footwork", "joints", "fire", "macro_in_joint")
                }
                for side in ("a", "b")
            },
        }
        for e in meta.get("action_log") or []
    ]
    winner = (meta.get("result") or {}).get("winner")
    p1 = (meta.get("p1") or {}).get("name")
    p2 = (meta.get("p2") or {}).get("name")
    out["meta"]["winner"] = (
        "Fighter A wins"
        if winner and winner == p1
        else "Fighter B wins"
        if winner and winner == p2
        else "Draw"
    )
    out["meta"]["provenance"] = {
        k: v
        for k, v in (meta.get("provenance") or {}).items()
        if k
        in (
            "benchmark_version",
            "physics_version",
            "prompt_version",
            "spec_fingerprint",
            "seed",
            "match_length",
            "max_turns",
            "fallback_policy",
            "fallback_used",
            "ranking_eligible",
        )
    }
    out["events"] = []
    for ev in replay.get("events") or []:
        clean = {
            k: ev[k] for k in ("f", "k", "x", "y", "d", "s", "l", "part") if k in ev
        }
        by = ev.get("by")
        if by == (meta.get("p1") or {}).get("name"):
            clean["by"] = "Fighter A"
        elif by == (meta.get("p2") or {}).get("name"):
            clean["by"] = "Fighter B"
        out["events"].append(clean)
    out["thoughts"] = [
        dict(
            f=t.get("f", 0),
            turn=t.get("turn", 0),
            a="Reasoning hidden until reveal",
            b="Reasoning hidden until reveal",
        )
        for t in replay.get("thoughts") or []
    ]
    return out
