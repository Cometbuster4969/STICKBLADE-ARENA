#!/usr/bin/env python3
"""One command: replay corpus in, postable 9:16 clips out.

    python tools/clip_make.py /path/to/replays --out-dir clips --top 3

It ranks the corpus (see `clip_pick.py`), renders the winners to MP4 with
synthesised sound, and writes a caption file per clip. Nothing is uploaded
and nothing is posted — publishing is a separate, deliberate step, and the
first twenty captions deserve a human read anyway (docs/CLIP_PIPELINE.md).

Two safety rails, both on by default:

* **Blind matches are skipped unless you pass `--voted`.** A blind replay
  hides model identities because the vote is what moves the leaderboard.
* **`--publish` hands the fresh clips to `clip_publish.py`**, which hosts
  them publicly and posts them to Instagram — see "Publishing" in
  docs/CLIP_PIPELINE.md. Without it nothing leaves the machine.
* **Already-made clips are skipped** via a ledger file (`--ledger`), so a
  nightly run over the same corpus doesn't re-render or re-post the same
  fight.

Examples
--------
    # what would I post, without rendering anything?
    python tools/clip_make.py research/replays --dry-run

    # render the best three, with a voted manifest exported from the DB
    python tools/clip_make.py research/replays --out-dir clips --top 3 \\
        --voted voted.json

    # one specific replay, custom headline
    python tools/clip_make.py research/replays/abc123def456.json \\
        --hook "THE 1 HIT THAT ENDED IT"
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import clip_pick  # noqa: E402
from clip_pick import ClipRefused  # noqa: E402


def gather(targets):
    """Expand directories and globs into a list of replay JSON paths."""
    paths = []
    for t in targets:
        if os.path.isdir(t):
            paths.extend(sorted(glob.glob(os.path.join(t, "*.json"))))
        elif any(ch in t for ch in "*?["):
            paths.extend(sorted(glob.glob(t)))
        else:
            paths.append(t)
    return [p for p in paths if os.path.isfile(p)]


def load_ledger(path):
    if not path or not os.path.exists(path):
        return {"clips": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            return {"clips": data}
        data.setdefault("clips", [])
        return data
    except (OSError, ValueError):
        return {"clips": []}


def save_ledger(path, ledger):
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, indent=2, sort_keys=True)
        fh.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Rank replays and render 9:16 clips (local MP4, no upload).")
    ap.add_argument("targets", nargs="*", default=[],
                    help="replay JSON file(s) or directories (omit with --db)")
    ap.add_argument("--out-dir", default="clips", help="where MP4s and captions go")
    ap.add_argument("--top", type=int, default=1, help="how many clips to render")
    ap.add_argument("--seconds", type=float, default=14.0,
                    help="clip length before the end card")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--db", action="store_true",
                    help="read the corpus straight out of the arena database "
                         "instead of a directory of files")
    ap.add_argument("--backend", default="auto", choices=["auto", "local", "supabase"],
                    help="which store --db should use (auto: Supabase if "
                         "SUPABASE_URL/SUPABASE_KEY are set, else SQLite)")
    ap.add_argument("--data-dir", default=None,
                    help="SQLite root for --backend local "
                         "(else STICKBLADE_DATA_DIR or arena_data/)")
    ap.add_argument("--days", type=float, default=7.0,
                    help="how far back --db looks (default 7)")
    ap.add_argument("--limit", type=int, default=500,
                    help="max matches to pull from the DB (default 500)")
    ap.add_argument("--weapon", default=None, help="only this weapon")
    ap.add_argument("--mode", default=None, help="macro | joint")
    ap.add_argument("--arena", default=None, help="normal | ice | low_gravity")
    ap.add_argument("--only-voted", dest="only_voted", action="store_true",
                    help="with --db, consider only matches that have been "
                         "voted on (default: every finished match; the picker "
                         "still refuses unvoted blind ones)")
    ap.add_argument("--corpus-dir", default=None,
                    help="where --db writes the replay JSONs it pulls "
                         "(default: a temp dir)")
    ap.add_argument("--voted", default=None,
                    help="extra JSON list of voted match ids (--db reads the "
                         "real ones from the database automatically)")
    ap.add_argument("--allow-unvoted", action="store_true",
                    help="clip blind matches without a voted manifest — "
                         "spoils the vote, use deliberately")
    ap.add_argument("--ledger", default=None,
                    help="JSON ledger of clips already made (skipped on re-run)")
    ap.add_argument("--force", action="store_true", help="ignore the ledger")
    ap.add_argument("--hook", default=None, help="override the headline")
    ap.add_argument("--dry-run", action="store_true",
                    help="rank and print, render nothing")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--publish", action="store_true",
                    help="after rendering, upload + post via clip_publish.py")
    ap.add_argument("--publish-auto", action="store_true",
                    help="post without the interactive y/n prompt")
    ap.add_argument("--publish-limit", type=int, default=1,
                    help="how many of the fresh clips to publish (default 1)")
    ap.add_argument("--post-ledger", default=None,
                    help="JSON of posts already made "
                         "(default <out-dir>/posted.json)")
    ap.add_argument("--link", default="", help="URL to put in the caption")
    a = ap.parse_args(argv)

    voted = clip_pick.load_voted(a.voted) if a.voted else set()
    names_by_id = {}

    if a.db:
        import clip_source
        corpus_dir = a.corpus_dir or os.path.join(
            tempfile.gettempdir(), "stickblade_clips_corpus")
        res = clip_source.corpus(
            out_dir=corpus_dir, backend=a.backend, root=a.data_dir,
            days=a.days, limit=a.limit, weapon=a.weapon, mode=a.mode,
            arena=a.arena, only_voted=a.only_voted, verbose=True)
        paths = res["paths"]
        voted |= set(res["voted"])
        names_by_id = res.get("names") or {}
        print(f"[db] {res['stats']['matches']} match(es), "
              f"{res['stats']['voted']} voted, "
              f"{res['stats']['replays']} replay(s) pulled → {corpus_dir}")
        if res["missing"]:
            print(f"[db] {len(res['missing'])} match(es) had no stored replay")
    else:
        paths = gather(a.targets)

    if not paths:
        if a.db:
            print("the database has no finishable replays for that filter "
                  "(try --days 30, or --only-voted off)", file=sys.stderr)
        else:
            print("no replay files found", file=sys.stderr)
        return 2

    voted = voted or None
    picked, refused = clip_pick.rank(paths, voted=voted,
                                     allow_unvoted=a.allow_unvoted,
                                     names_by_id=names_by_id)
    if refused:
        print(f"skipped {len(refused)} file(s):")
        for reason in refused[:12]:
            print("  - " + reason.replace("\n", " ")[:160])
        if len(refused) > 12:
            print(f"  … and {len(refused) - 12} more")

    ledger = load_ledger(a.ledger)
    done = {c.get("match_id") for c in ledger["clips"]} if ledger["clips"] else set()
    fresh = [d for d in picked if a.force or d["match_id"] not in done]
    chosen = fresh[:max(1, a.top)]

    if not chosen:
        print("nothing new to render (everything in the corpus is already in "
              "the ledger — pass --force to re-render)")
        return 0

    print(f"\n{len(picked)} clip-worthy replay(s), top {len(chosen)}:")
    for rank, d in enumerate(chosen, 1):
        b = d["beats"]
        print(f"  {rank}. {d['score']:5.1f}  {d['match_id']}  {d['headline']}")
        print(f"     {d['trait']} · {d['turn']} turns · "
              f"{b['duration_s']}s · {'; '.join(d['reasons'][:3])}")
    if a.dry_run:
        print("\n--dry-run: nothing rendered")
        return 0

    import clip_render  # imported late: pygame is only needed when rendering

    os.makedirs(a.out_dir, exist_ok=True)
    made = []
    for d in chosen:
        out = os.path.join(a.out_dir, f"{d['match_id']}.mp4")
        cap_path = os.path.join(a.out_dir, f"{d['match_id']}.txt")
        print(f"\nrendering {d['match_id']} → {out}")
        res = clip_render.render(d["path"], out_path=out, seconds=a.seconds,
                                 out_fps=a.fps,
                                 hook=a.hook or d["headline"],
                                 audio=not a.no_audio,
                                 names=d.get("names"))
        r = d["replay"]
        text = clip_pick.caption(r, clip_pick.beats(r), link=a.link,
                                 trailer="match id", names=d.get("names"),
                                 headline_text=d["headline"])
        with open(cap_path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"  {res['duration_s']}s · {res['bytes'] / 1e6:.1f} MB · "
              f"caption → {cap_path}")
        made.append({"match_id": d["match_id"], "score": d["score"],
                     "trait": d["trait"], "file": os.path.basename(out),
                     "caption": os.path.basename(cap_path),
                     "headline": d["headline"], "source": os.path.abspath(d["path"])})
        if a.ledger:
            ledger["clips"].append(made[-1])
            save_ledger(a.ledger, ledger)

    print(f"\ndone: {len(made)} clip(s) in {a.out_dir}")

    if not a.publish:
        print("Review each caption before posting — see docs/CLIP_PIPELINE.md "
              "for the posting checklist, or pass --publish to automate it.")
        return 0

    import clip_publish
    fresh = [os.path.join(a.out_dir, m["file"])
             for m in made[:max(1, a.publish_limit)]]
    argv = fresh + ["--ledger", a.post_ledger or
                    os.path.join(a.out_dir, "posted.json")]
    if a.publish_auto:
        argv.append("--auto")
    print(f"\npublishing {len(fresh)} clip(s) via clip_publish.py")
    return clip_publish.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
