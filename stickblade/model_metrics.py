"""Backend-independent descriptive metrics over an explicit filtered match set.

Matches are distinct fights; side_appearances and latency_samples have their
own units. Self-play contributes one draw, not two independent skill results.
Wilson intervals for half-draw scores are descriptive approximations, not
independent-human agreement or a proof of model superiority.
"""

from __future__ import annotations

import math
from collections import defaultdict

PROVISIONAL_N = 10


def score_interval(score, n):
    if not n:
        return None, None, None
    p = score / n
    z = 1.96
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(p, 4), round(max(0, center - half), 4), round(min(1, center + half), 4)


def aggregate_metrics(rows, votes=None):
    votes = votes or {}
    buckets = {}
    seen = set()
    for index, row in enumerate(rows):
        r = dict(row)
        # A missing id in old offline fixtures is not a shared identity.
        identity = r.get("id") or ("row", index)
        if identity in seen or r.get("damage_dealt_a") is None:
            continue
        seen.add(identity)
        sides = defaultdict(list)
        for side, model in (
            ("a", r.get("model_b") if r.get("flip") else r.get("model_a")),
            ("b", r.get("model_a") if r.get("flip") else r.get("model_b")),
        ):
            if model:
                sides[model].append(side)
        winner = str(r.get("winner_side") or "").lower()
        method = r.get("method") or ""
        for model, own_sides in sides.items():
            m = buckets.setdefault(model, defaultdict(float))
            m["model"] = model
            m["matches"] += 1
            m["side_appearances"] += len(own_sides)
            self_play = len(own_sides) == 2
            m["self_play_matches"] += self_play
            m["fallback_matches"] += bool(r.get("fallback_used"))
            if r.get("avg_distance") is not None:
                m["distance_sum"] += float(r["avg_distance"])
                m["distance_samples"] += 1
            if winner == "draw" or self_play:
                m["draws"] += 1
            elif winner in ("a", "b"):
                m["wins" if winner in own_sides else "losses"] += 1
            else:
                m["unknown_results"] += 1
            m["lethal_hits"] += method == "kill" and winner in own_sides
            m["survived"] += not (method == "kill" and winner not in own_sides)
            m["timeouts"] += method.startswith("timeout")
            choice = votes.get(r.get("id"))
            if (
                choice in ("a", "b", "draw")
                and r.get("ranking_eligible") is not False
                and r.get("ranking_eligible") != 0
                and not r.get("fallback_used")
            ):
                m["voted_matches"] += 1
                m["preferred"] += (
                    0.5 if self_play or choice == "draw" else int(choice in own_sides)
                )
            for side in own_sides:
                m["turns"] += max(0, int(r.get("turns") or 0))
                for col, dest in (
                    ("damage_dealt", "damage"),
                    ("hits_landed", "hits_landed"),
                    ("hits_attempted", "hits_attempted"),
                    ("fallback_turns", "fallback_turns"),
                    ("invalid_actions", "invalid_actions"),
                ):
                    m[dest] += float(r.get(f"{col}_{side}") or 0)
                latency = float(r.get(f"latency_ms_{side}") or 0)
                if latency > 0:
                    m["latency_sum"] += latency
                    m["latency_samples"] += 1
                    m["latency_max"] = max(m["latency_max"], latency)
    out = []
    for m in buckets.values():
        n, t, attempts = m["matches"], m["turns"], m["hits_attempted"]
        preference, pref_lo, pref_hi = score_interval(
            m["preferred"], m["voted_matches"]
        )
        win, win_lo, win_hi = score_interval(
            m["wins"] + 0.5 * m["draws"], m["wins"] + m["losses"] + m["draws"]
        )
        decided = m["wins"] + m["losses"]
        decisive, decisive_lo, decisive_hi = score_interval(m["wins"], decided)
        rec = {
            k: int(m[k])
            for k in (
                "matches",
                "side_appearances",
                "self_play_matches",
                "wins",
                "losses",
                "draws",
                "unknown_results",
                "voted_matches",
                "hits_landed",
                "hits_attempted",
                "latency_samples",
                "fallback_matches",
            )
        }
        rec.update(
            {
                "model": m["model"],
                "win_rate": win,
                "win_rate_lo": win_lo,
                "win_rate_hi": win_hi,
                "decisive_win_rate": decisive,
                "decisive_win_rate_lo": decisive_lo,
                "decisive_win_rate_hi": decisive_hi,
                "preference_rate": preference,
                "preference_rate_lo": pref_lo,
                "preference_rate_hi": pref_hi,
                "preference_provisional": m["voted_matches"] < PROVISIONAL_N,
                "provisional": n < PROVISIONAL_N,
                "damage_per_turn": round(m["damage"] / t, 2) if t else None,
                "contacts_per_decision": round(m["hits_landed"] / attempts, 3)
                if attempts
                else None,
                # Deprecated API alias. This is NOT a probability.
                "hit_rate": round(m["hits_landed"] / attempts, 3) if attempts else None,
                "fallback_rate": round(m["fallback_turns"] / t, 3) if t else None,
                "fallback_match_rate": round(m["fallback_matches"] / n, 3),
                "invalid_action_rate": round(m["invalid_actions"] / t, 3)
                if t
                else None,
                "lethal_rate": round(m["lethal_hits"] / n, 3),
                "survival_rate": round(m["survived"] / n, 3),
                "timeout_rate": round(m["timeouts"] / n, 3),
                "avg_distance": round(m["distance_sum"] / m["distance_samples"], 1)
                if m["distance_samples"]
                else None,
                "latency_ms_mean": round(m["latency_sum"] / m["latency_samples"], 1)  # mean of per-match means
                if m["latency_samples"]
                else None,
                "latency_ms_max": round(m["latency_max"], 1)  # max per-match mean latency
                if m["latency_samples"]
                else None,
            }
        )
        out.append(rec)
    return sorted(out, key=lambda r: (-(r["win_rate"] or 0), r["model"]))
