"""Shared vote validation and Elo arithmetic; persistence owns transactions."""

K_FACTOR = 32
START_ELO = 1000.0


def vote_fields(choice, axes=None, confidence=None, voter_tier="casual"):
    if choice not in ("a", "b", "draw"):
        raise ValueError("choice must be a, b, or draw")
    axes = axes or {}
    for value in axes.values():
        if value is not None and value not in ("a", "b", "draw"):
            raise ValueError("invalid vote axis")
    if confidence is not None and (
        isinstance(confidence, bool)
        or not isinstance(confidence, int)
        or not 1 <= confidence <= 5
    ):
        raise ValueError("confidence must be 1..5")
    if voter_tier not in ("casual", "expert"):
        raise ValueError("invalid voter tier")
    return {
        **{k: axes.get(k) for k in ("execution", "entertainment", "deserved")},
        "confidence": int(confidence) if confidence is not None else None,
        "voter_tier": voter_tier,
    }


def elo_delta(ra, rb, choice):
    expected = 1 / (1 + 10 ** ((rb - ra) / 400))
    delta = K_FACTOR * ({"a": 1, "b": 0, "draw": 0.5}[choice] - expected)
    return delta, -delta
