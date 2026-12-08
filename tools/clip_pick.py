"""Pick clip-worthy replays and write the words that go with them.

Two jobs, both pure functions over a replay JSON — no pygame, no network,
no database, so this module is cheap to test and can run anywhere:

1. **Scoring.** Which fights are worth posting, and *which beats* in them
   (first blood, the near-death moment, the finisher). Every signal comes
   from data the replay already records: `events[]` carries damage, the
   sharp-zone flag, the lethal flag and the body part; `frames[0..1]` are
   the two HP totals; `frames[2]` is the turn number.

2. **Words.** A headline and a caption built only from numbers that are in
   the replay. This is deliberate: the project's whole claim is that its
   numbers are reproducible, so a caption may never assert something the
   clip does not show. (The optional LLM polish in `brains.commentator_roast`
   is *not* wired in here on purpose — see docs/CLIP_PIPELINE.md.)

**The integrity rule.** A blind match's replay hides model identity on
purpose (`workers.py`: "blind mode: hide model identity in the replay
itself") because the vote is what moves the leaderboard. A clip that names
the models before the vote window closes spoils the only thing the
benchmark is measuring. So `check_eligible()` refuses a blind replay unless
the match id appears in a voted manifest — pass `--voted` with a JSON list
of match ids that have already been voted on.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from clip_replay import START_HP, Replay

# --- traits, in priority order (first match wins for the headline) --------
TRAIT_COMEBACK = "comeback"
TRAIT_KO = "ko"
TRAIT_SHARP = "sharp"
TRAIT_DEFAULT = "default"

_HASHLEN = 12
_ID_RE = re.compile(r"^[a-f0-9]{12}$")


class ClipRefused(Exception):
    """Raised when a replay must not be clipped (blind + not yet voted)."""


# --------------------------------------------------------------- analysis
def beats(r: Replay):
    """The three moments a clip is built around, as source frame numbers."""
    hits = [e for e in r.events if e.get("k") == "hit"]
    damaging = [e for e in hits if float(e.get("d") or 0) > 0]

    first_blood = damaging[0] if damaging else (hits[0] if hits else None)
    best_hit = max(damaging, key=lambda e: float(e.get("d") or 0)) if damaging else None

    lethal = [e for e in hits if int(e.get("l") or 0)]
    finisher = lethal[-1] if lethal else (damaging[-1] if damaging else None)

    # The eventual winner's lowest HP — a comeback is depth, not vibes.
    winner = r.winner_side
    side = 0 if winner is None else winner
    lo_hp, lo_frame = START_HP, 0
    for i in range(r.n_frames):
        hp = r.hp(i)[side]
        if hp < lo_hp:
            lo_hp, lo_frame = hp, i

    # Lead changes: how many times the HP graph crossed over.
    swings, prev = 0, None
    for i in range(0, r.n_frames, max(1, r.fps // 10)):
        h1, h2 = r.hp(i)
        sign = (h1 > h2) - (h1 < h2)
        if sign and prev is not None and sign != prev:
            swings += 1
        if sign:
            prev = sign

    return {
        "first_blood": first_blood,
        "best_hit": best_hit,
        "finisher": finisher,
        "near_death": {"hp": round(lo_hp, 1), "frame": lo_frame},
        "swings": swings,
        "turn": r.turn(r.last_index),
        "finish": r.finish,
        "duration_s": round(r.duration, 1),
        "winner_side": winner,
    }


def score(r: Replay, b=None):
    """0-100-ish drama score plus the reasons, so a pick is explainable."""
    b = b or beats(r)
    s, why = 0.0, []

    if b["finish"] == "ko":
        s += 18
        why.append("ended by KO")
    else:
        s += 4
        why.append("decided on points")

    hp = b["near_death"]["hp"]
    if hp <= 8:
        s += 22
        why.append(f"winner was down to {hp:g} HP")
    elif hp <= 20:
        s += 15
        why.append(f"winner survived at {hp:g} HP")
    elif hp <= 35:
        s += 8
        why.append(f"winner got as low as {hp:g} HP")
    elif hp <= 50:
        s += 3

    if b["best_hit"]:
        d = float(b["best_hit"].get("d") or 0)
        s += min(10.0, d / 4.0)
        if d >= 20:
            why.append(f"single hit for {d:g} damage")

    if b["finisher"] and int(b["finisher"].get("s") or 0):
        s += 8
        why.append("finisher landed on a sharp zone")

    s += min(10.0, 2.0 * b["swings"])
    if b["swings"] >= 3:
        why.append(f"{b['swings']} lead changes")

    dur = b["duration_s"]
    if dur < 4:
        s -= 8
        why.append("over almost immediately (nothing to watch)")
    elif 6 <= dur <= 40:
        s += 6
    elif dur > 55:
        s -= 6
        why.append("long and mostly static")

    return round(s, 1), why


def trait_of(r: Replay, b) -> str:
    if b["near_death"]["hp"] <= 25 and b["finish"] == "ko":
        return TRAIT_COMEBACK
    if b["finish"] == "ko":
        return TRAIT_KO
    if int((b["finisher"] or {}).get("s") or 0):
        return TRAIT_SHARP
    return TRAIT_DEFAULT


def clip_window(r: Replay, b, seconds=18.0):
    """Source-frame window to render: the beats, not the whole match."""
    fps = float(r.fps or 30)
    fin = b["finisher"] or b["best_hit"]
    end = float(fin["f"] + 0.4 * fps) if fin else float(r.last_index)
    end = min(end, float(r.last_index))
    start = max(0.0, end - seconds * fps)
    # Pull the window back to include first blood, but only if that costs at
    # most half the requested length — otherwise a 12 s clip of a slow opener
    # silently becomes a 30 s one.
    fb = b["first_blood"]
    if fb is not None and fb["f"] < start:
        candidate = max(0.0, float(fb["f"]) - 1.0 * fps)
        if (start - candidate) <= 0.5 * seconds * fps:
            start = candidate
    return start, end


# ------------------------------------------------------------------ words
def _short(name: str) -> str:
    """'openai/gpt-4o-mini' -> 'GPT-4O-MINI'; 'mock:duelist' -> 'DUELIST'."""
    n = str(name or "").strip()
    for sep in ("/", ":"):
        if sep in n:
            n = n.split(sep)[-1]
    n = n.replace("_", " ").replace("-", "-")
    return n.upper()[:28]


def _subject(r: Replay, side, names=None) -> str:
    """A name that is always safe to print.

    `names` (side -> model id) comes from the database for matches that have
    already been voted on — see clip_source. Without it, a blind replay only
    ever yields the corner, never an identity.
    """
    if side is None:
        return "NOBODY"
    if names and names.get(side):
        return _short(names[side])
    if r.blind:
        return f"THE {r.corner(side)} FIGHTER"
    return _short(r.label(side))


HOOK_VARIANTS = 3        # every trait family has three phrasings


def _variant_index(r: Replay, count=HOOK_VARIANTS, variant=None):
    """Deterministic phrasing index — same match, same words, always."""
    if variant is not None:
        return int(variant) % count
    h = hashlib.sha1(r.match_id.encode("utf-8")).digest()
    return h[0] % count


def _pick_variant(r: Replay, options, variant=None):
    return options[_variant_index(r, len(options), variant)]


def headline(r: Replay, b=None, names=None, variant=None) -> str:
    b = b or beats(r)
    trait = trait_of(r, b)
    w = _subject(r, b["winner_side"], names)
    l = _subject(r, None if b["winner_side"] is None else 1 - b["winner_side"],
                 names)
    hp = b["near_death"]["hp"]
    turns = b["turn"]

    if trait == TRAIT_COMEBACK:
        return _pick_variant(r, [
            f"{w} WINS WITH {hp:g} HP LEFT",
            f"{hp:g} HP FROM DEAD — {w} TAKES IT",
            f"{w} SURVIVES ON {hp:g} AND FINISHES IT",
        ], variant)
    if trait == TRAIT_KO:
        return _pick_variant(r, [
            f"{w} DROPS {l} IN {turns} TURNS",
            f"ONE CLEAN FINISHER — {w} WINS",
            f"{l} NEVER GOT UP",
        ], variant)
    if trait == TRAIT_SHARP:
        # No "kill" wording here: a sharp-zone finisher can also end a match
        # on points, and the headline may not claim a finish the replay
        # does not record.
        # Every variant names the winner: a hook with no subject does not
        # work as a screenshot or a first frame.
        return _pick_variant(r, [
            f"{w} FINDS THE SHARP EDGE",
            f"{w} LANDS IT ON THE SHARP ZONE",
            f"{w} TAKES IT ON A SHARP-ZONE FINISHER",
        ], variant)
    return _pick_variant(r, [
        f"{turns} TURNS, POINTS DECISION — {w} EDGES IT",
        f"{w} WINS ON POINTS, {hp:g} HP LEFT",
        f"A GRIND TO THE WIRE — {w} TAKES THE DECISION",
    ], variant)


def caption(r: Replay, b=None, link="", trailer="", names=None,
            headline_text=None):
    b = b or beats(r)
    prov = r.provenance()
    w = _subject(r, b["winner_side"], names)
    l = _subject(r, None if b["winner_side"] is None else 1 - b["winner_side"],
                 names)
    best = float((b["best_hit"] or {}).get("d") or 0)
    sharp = ", ".join(z.replace("_", " ") for z in r.sharp) or "none"

    lines = [
        headline_text or headline(r, b, names),
        "",
        f"{w} beat {l} in {b['turn']} turns ({r.weapon}, sharp zone: {sharp}).",
        f"Biggest single hit: {best:g} damage. "
        f"Lowest HP the winner reached: {b['near_death']['hp']:g}.",
        "",
        "Simulated ragdoll fight — a physics benchmark, not a claim about "
        "real-world model capability.",
        f"Reproducible: spec {prov.get('spec_fingerprint', '?')} · "
        f"seed {prov.get('seed', '?')} · physics {prov.get('physics_version', '?')}",
    ]
    if link:
        lines += ["", f"Vote on the live arena: {link}"]
    if trailer:
        lines += [f"{trailer}: {r.match_id}"]
    lines += ["", "#LLM #AI #benchmark #physics #ragdoll #AIarena"]
    return "\n".join(lines)


# ------------------------------------------------------------- integrity
def load_voted(path):
    """Manifest of match ids that have already been voted on.

    Accepts a JSON list, or an object with a "voted" key (so a future
    `storage.export_*` write-out drops in unchanged).
    """
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("voted") or data.get("match_ids") or data.get("ids") or []
    out = set()
    for item in data:
        if isinstance(item, dict):
            mid = item.get("match_id") or item.get("id") or ""
        else:
            mid = str(item)
        if mid:
            out.add(mid)
    return out


def check_eligible(r: Replay, voted=None, allow_unvoted=False, names=None):
    """Refuse to clip a blind match whose vote window is still open."""
    if names and r.blind and not (voted and r.match_id in voted):
        raise ClipRefused(
            f"{r.match_id or '<unknown match>'}: refusing to put model names "
            f"on a blind replay that has not been voted on. The corner labels "
            f"are the point until the vote closes.")
    if allow_unvoted or not r.blind:
        return
    if voted and r.match_id and r.match_id in voted:
        return
    raise ClipRefused(
        f"{r.match_id or '<unknown match>'}: replay is blind (identities are "
        f"hidden until the vote) and the match is not in the voted manifest. "
        f"Posting it would spoil the vote the leaderboard is built on. Pass "
        f"--voted <manifest.json> once it has been voted, or --allow-unvoted "
        f"to override deliberately.")


def match_id_of(path):
    """Match id from the filename, or a stable pseudo-id from provenance.

    Production replays are stored as `<match_id>.json`. A corpus assembled by
    hand (`tools/run_match.py simulate --out …`) has arbitrary names, so fall
    back to the provenance triple that identifies the fight: seed + both
    requested models + weapon. Same fight -> same id, without the database.
    """
    stem = os.path.splitext(os.path.basename(path))[0]
    if _ID_RE.match(stem):
        return stem
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return ""
    if isinstance(data, dict) and "frames" not in data:
        data = data.get("replay") or {}
    prov = (data.get("meta") or {}).get("provenance") or {}
    bits = [str(prov.get(k, "")) for k in
            ("seed", "model_requested_a", "model_requested_b")]
    bits.append(str((data.get("meta") or {}).get("weapon", "")))
    if not any(bits):
        return ""
    return "p" + hashlib.sha1("|".join(bits).encode()).hexdigest()[:_HASHLEN - 1]


def fight_hash(r):
    """Fingerprint of the *fight*, not the file.

    Two recordings of the same seed differ in bytes — telemetry latency,
    timestamps — but their pose stream and event stream are identical. Hash
    those, so a corpus that ends up with the same fight twice is caught (the
    balance report had to learn this about duplicated rows; same lesson).
    """
    h = hashlib.sha1()
    h.update(json.dumps(r.frames, separators=(",", ":")).encode())
    h.update(json.dumps(r.events, separators=(",", ":")).encode())
    return h.hexdigest()


def analyse(path, voted=None, allow_unvoted=False, names=None):
    """Load, vet and score one replay file."""
    r = Replay.load(path, match_id=match_id_of(path))
    check_eligible(r, voted=voted, allow_unvoted=allow_unvoted, names=names)
    b = beats(r)
    s, why = score(r, b)
    trait = trait_of(r, b)
    return {"path": path, "match_id": r.match_id, "score": s,
            "fight_hash": fight_hash(r), "names": names,
            "trait": trait, "hook_variant": _variant_index(r),
            "reasons": why, "headline": headline(r, b, names),
            "beats": {k: v for k, v in b.items() if k != "turn"},
            "turn": b["turn"], "window": clip_window(r, b),
            "replay": r}


def rank(paths, voted=None, allow_unvoted=False, names_by_id=None):
    """Score many replays, best first. Refusals are reported, not raised.

    `names_by_id` maps a match id to `{0: model_a, 1: model_b}` for matches
    that have been voted on — the clip pipeline reads it out of the database
    so a revealed match can name its models.
    """
    picked, refused, seen = [], [], {}
    names_by_id = names_by_id or {}
    for p in sorted(paths):
        names = names_by_id.get(match_id_of(p))
        try:
            item = analyse(p, voted=voted, allow_unvoted=allow_unvoted,
                           names=names)
        except ClipRefused as e:
            refused.append(str(e))
            continue
        except (ValueError, OSError) as e:
            refused.append(f"{p}: {e}")
            continue
        # Same fight recorded twice is one clip, not two — the same lesson the
        # balance report had to learn about duplicated rows.
        first = seen.get(item["fight_hash"])
        if first:
            refused.append(f"{p}: duplicate fight of {first} (same poses and "
                           f"events, different file bytes)")
            continue
        seen[item["fight_hash"]] = p
        picked.append(item)
    picked.sort(key=lambda d: (-d["score"], d["match_id"]))
    _spread_headlines(picked)
    return picked, refused


def _spread_headlines(items):
    """Avoid handing a batch of clips the same hook sentence.

    Variant selection is per-match (so a re-render is stable), which means a
    corpus can legitimately produce the same line twice. When it does, walk
    the other templates until one is unused — still deterministic, since it
    depends only on the corpus and the ranking order.
    """
    used = set()
    for item in items:
        r = item.get("replay")
        key = (item["trait"], item["hook_variant"])
        if key in used and r is not None:
            for step in range(1, HOOK_VARIANTS + 1):
                v = (item["hook_variant"] + step) % HOOK_VARIANTS
                if (item["trait"], v) not in used:
                    item["headline"] = headline(r, beats(r),
                                                item.get("names"), variant=v)
                    item["hook_variant"] = v
                    key = (item["trait"], v)
                    break
        used.add(key)
