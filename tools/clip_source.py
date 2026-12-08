"""Read the clip corpus out of the arena's own database.

`clip_make.py` can take a directory of replay files, but the place replays
actually live is the arena's storage: `LocalStorage` (SQLite + `replays/*.json`)
or `SupabaseStorage` (Postgres + a Storage bucket). This module is the
adapter — it picks the same backend the server would pick, asks it which
matches are worth looking at, and materialises their replays into a scratch
directory for `clip_pick` / `clip_render`.

Two things come straight out of the database and are *not* guessed:

* **who has already been voted on** — `matches.voted` (and any row in
  `votes`). That is the manifest the integrity rule needs; there is no
  hand-maintained JSON to drift.
* **whether a match was blind** — `matches.blind`. A blind match's replay
  has the identities stripped at write time, so the picker can also tell on
  its own; the column is the authoritative answer.

Usage
-----
    python tools/clip_source.py --days 7 --list          # what's available
    python tools/clip_source.py --days 7 --out corpus/    # dump replays

`--backend auto` (the default) uses Supabase when `SUPABASE_URL` and
`SUPABASE_KEY` are set, exactly like `stickblade/runtime.py`, and falls back
to the local SQLite store (`STICKBLADE_DATA_DIR`, else `arena_data/`).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STICKBLADE = os.path.join(REPO, "stickblade")
if STICKBLADE not in sys.path:
    sys.path.insert(0, STICKBLADE)


# ------------------------------------------------------------------ store
def open_store(backend="auto", root=None):
    """Return (store, backend_name) using the same rules as the server."""
    has_sb = bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_KEY"))
    if backend in ("auto", "supabase") and has_sb:
        from storage_supabase import SupabaseStorage
        return SupabaseStorage(), "supabase"
    if backend == "supabase":
        raise RuntimeError(
            "backend=supabase needs SUPABASE_URL and SUPABASE_KEY in the "
            "environment (the server reads them the same way).")
    from storage import LocalStorage
    root = root or os.environ.get("STICKBLADE_DATA_DIR") or os.path.join(
        REPO, "arena_data")
    return LocalStorage(root=root), "local"


# ---------------------------------------------------------------- filters
def is_voted(row):
    """Voted = the `voted` flag, or an actual vote row (belt and braces)."""
    if int(row.get("voted") or 0):
        return True
    return bool(row.get("votes"))


def select(store, days=None, since=None, until=None, limit=500,
           weapon=None, mode=None, arena=None, blind=None,
           only_voted=False, min_turns=None, verbose=False):
    """Query finished matches, then filter them the way a curator wants."""
    if days is not None and since is None:
        since = time.time() - float(days) * 86400
    rows = store.export_matches(since=since, until=until, limit=limit)
    out = []
    for r in rows:
        if (r.get("status") or "done") != "done":
            continue
        if weapon and (r.get("weapon") or "sword") != weapon:
            continue
        if mode and (r.get("mode") or "macro") != mode:
            continue
        if arena and (r.get("arena") or "normal") != arena:
            continue
        if blind is not None and bool(int(r.get("blind") or 0)) != bool(blind):
            continue
        if only_voted and not is_voted(r):
            continue
        if min_turns and int(r.get("turns") or 0) < int(min_turns):
            continue
        r["_voted"] = is_voted(r)
        out.append(r)
    if verbose:
        print(f"[clip_source] {len(rows)} finished match(es) in range, "
              f"{len(out)} after filters", file=sys.stderr)
    return out


def voted_ids(rows):
    return {r["id"] for r in rows if r.get("_voted") or is_voted(r)}


def canvas_names(rows):
    """{match_id: {0: model, 1: model}} for matches that may be named.

    Only *voted* rows are included: before the vote the canvas slots are the
    whole point, and the picker refuses to reveal them. `flip` is what maps
    the user's pick order onto the canvas sides (workers.py sets it per
    match), so side 0 is `model_a` unless the flip bit is set.
    """
    names = {}
    for r in rows:
        if not (r.get("_voted") or is_voted(r)):
            continue
        a, b = r.get("model_a"), r.get("model_b")
        if not (a and b):
            continue
        names[r["id"]] = {0: b, 1: a} if int(r.get("flip") or 0) else {0: a, 1: b}
    return names


# ----------------------------------------------------------- materialise
def materialise(store, rows, out_dir, verbose=False):
    """Write each match's replay JSON to `<out_dir>/<match_id>.json`.

    Filenames matter: `clip_pick.match_id_of()` reads the id from the stem,
    so the clip's ledger entry, the caption's "match id" line and the
    database row all agree.
    """
    os.makedirs(out_dir, exist_ok=True)
    paths, missing = [], []
    for r in rows:
        mid = r["id"]
        replay = store.get_replay(mid)
        if not replay:
            missing.append(mid)
            continue
        path = os.path.join(out_dir, f"{mid}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(replay, fh, separators=(",", ":"))
        paths.append(path)
    if verbose and missing:
        print(f"[clip_source] {len(missing)} match(es) have no stored replay "
              f"(older than the replay bucket?) — skipped", file=sys.stderr)
    return paths, missing


def corpus(store=None, out_dir=None, backend="auto", root=None, **filters):
    """One call: pick a backend, query, dump replays, return everything.

    Returns a dict with `paths`, `voted` (the manifest for clip_pick), the
    raw `rows`, `missing` replay ids and a few `stats` for printing.
    """
    verbose = filters.pop("verbose", False)
    store = store or open_store(backend=backend, root=root)[0]
    rows = select(store, verbose=verbose, **filters)
    out_dir = out_dir or os.path.join(
        os.environ.get("TMPDIR", "/tmp"), "stickblade_clips_corpus")
    paths = []
    missing = []
    if rows:
        paths, missing = materialise(store, rows, out_dir, verbose=verbose)
    return {"paths": paths, "voted": voted_ids(rows),
            "names": canvas_names(rows), "rows": rows,
            "missing": missing, "out_dir": out_dir,
            "stats": {"matches": len(rows), "replays": len(paths),
                      "voted": sum(1 for r in rows if is_voted(r))}}


# -------------------------------------------------------------------- cli
def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Inspect / export the clip corpus from the arena database.")
    ap.add_argument("--backend", default="auto",
                    choices=["auto", "local", "supabase"])
    ap.add_argument("--data-dir", default=None,
                    help="SQLite root (else STICKBLADE_DATA_DIR or arena_data/)")
    ap.add_argument("--days", type=float, default=7.0,
                    help="look back this many days (default 7)")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--weapon", default=None)
    ap.add_argument("--mode", default=None)
    ap.add_argument("--arena", default=None)
    ap.add_argument("--blind", dest="blind", action="store_true", default=None)
    ap.add_argument("--only-voted", dest="only_voted", action="store_true",
                    help="list only matches that have been voted on (the "
                         "default lists everything finished; the picker still "
                         "refuses unvoted *blind* matches)")
    ap.add_argument("--min-turns", type=int, default=None)
    ap.add_argument("--out", default=None, help="directory to dump replays into")
    ap.add_argument("--list", action="store_true", help="print the candidates")
    a = ap.parse_args(argv)

    res = corpus(out_dir=a.out, backend=a.backend, root=a.data_dir,
                 days=a.days, limit=a.limit, weapon=a.weapon, mode=a.mode,
                 arena=a.arena, blind=a.blind, only_voted=a.only_voted,
                 min_turns=a.min_turns, verbose=True)
    st = res["stats"]
    print(f"[clip_source] {st['matches']} match(es), {st['voted']} voted, "
          f"{st['replays']} replay(s) available")
    if a.list:
        for r in res["rows"][:40]:
            flag = "voted" if is_voted(r) else "open "
            blind = "blind" if int(r.get("blind") or 0) else "named"
            print(f"  {r['id']}  {flag} {blind}  {r.get('weapon', '?'):6s} "
                  f"{r.get('model_a', '?')} vs {r.get('model_b', '?')} "
                  f"({r.get('turns', '?')} turns)")
    if res.get("out_dir") and res["paths"]:
        print(f"[clip_source] wrote {len(res['paths'])} replay(s) to "
              f"{res['out_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
