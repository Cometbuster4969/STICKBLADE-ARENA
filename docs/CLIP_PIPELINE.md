# Clip pipeline — replay → 9:16 video

Turning finished fights into vertical clips for Instagram Reels / YouTube
Shorts, without re-running matches, burning provider credits, or letting a
caption invent a number.

```
tools/clip_source.py  read the corpus out of the arena database
tools/clip_pick.py    score a replay, find its beats, write the words
tools/clip_replay.py  replay parsing + the source→output frame timeline
tools/clip_render.py  pygame → ffmpeg → 1080x1920 MP4
tools/clip_sfx.py     synthesised sound (no assets, no licences)
tools/clip_make.py    one command: corpus in, clips + captions out
```

Nothing here talks to a network, a database or a model provider. A clip is
a **re-draw of frames that were already recorded**.

## Why no re-simulation is needed

`stickblade/recorder.py` stores every frame's full pose, not just the turn
actions:

```
frames: [hp1, hp2, turn, over, x, y, angle × 11 bodies × 2 fighters]
```

70 numbers per frame for a sword fight (94 for the flail's chain, plus an
arrow block for the bow), sampled at 30 fps in production (the demo fixture
is 15 fps). Alongside it:

| field | what it gives you |
|---|---|
| `events[]` `{f, k, x, y, d, s, l, part}` | frame index, damage, sharp-zone flag, lethal flag, body part |
| `frames[0..1]` | both HP totals → comebacks are arithmetic, not vibes |
| `frames[2]` | turn number → cut points come for free |
| `thoughts[]` `{f, turn, a, b}` | what each model actually said |
| `meta.action_log[]` | each side's `action` + `footwork` per turn |
| `meta.provenance` | spec fingerprint, seed, model ids, versions |

So the renderer needs no physics engine, no API key and no determinism
guarantee beyond the recorded file itself.

## Quick start — against the real database

`--db` reads the corpus straight out of the arena's storage, using the same
backend the server would pick (`SupabaseStorage` when `SUPABASE_URL` and
`SUPABASE_KEY` are set, otherwise the local SQLite store at
`STICKBLADE_DATA_DIR`, else `arena_data/`):

```bash
pip install -r tools/requirements-clips.txt        # numpy (+ ffmpeg if you have none)

# what is available? (no rendering)
python tools/clip_source.py --days 7 --list
python tools/clip_make.py --db --days 7 --dry-run

# render the three best clips from the last week
python tools/clip_make.py --db --days 7 --top 3 --out-dir clips \
    --ledger clips/posted.json --link https://stickblade-arena.vercel.app

# production data, from a machine (or CI secret) that holds the credentials
SUPABASE_URL=… SUPABASE_KEY=… python tools/clip_make.py --db --backend supabase
```

`--db` queries `export_matches()` (finished matches only), then pulls each
match's replay blob with `get_replay()` into a scratch corpus directory
(`--corpus-dir`, default a temp dir). Two facts come from the database and
are never guessed:

| fact | column | effect |
|---|---|---|
| has this match been voted? | `matches.voted` (+ `votes` rows) | unlocks naming a blind match |
| was it blind? | `matches.blind` | replay identities are already stripped |
| which model was which canvas side? | `matches.flip` | `{0: model_a, 1: model_b}`, swapped when flipped |

So a **voted** blind match gets a real headline ("GPT-4O-MINI FINDS THE
SHARP EDGE") because `clip_source.canvas_names()` is allowed to resolve the
slots; an **unvoted** one is refused by the picker and never named.

Filters: `--weapon`, `--mode`, `--arena`, `--days`, `--limit`,
`--only-voted`. Useful knobs: `--ledger` (skip what you already made),
`--corpus-dir` (keep the pulled replays), `--link` (URL in the caption).

## Quick start — a folder of replay files

```bash
python tools/clip_make.py path/to/replays --dry-run       # rank, render nothing
python tools/clip_make.py path/to/replays --out-dir clips --top 3 --voted voted.json
```

`--out-dir` gets `<match_id>.mp4` and `<match_id>.txt` (the caption). Use
`--ledger clips/posted.json` to stop a nightly run re-rendering the same
fight, and `--voted voted.json` once you are clipping blind matches.

One-off renders:

```bash
python tools/clip_render.py stickblade-web/public/demo_replay.json --out demo.mp4
python tools/clip_render.py replay.json --still preview.png      # one frame
python tools/clip_render.py replay.json --hook "CUSTOM HEADLINE"
```

## Two rules the pipeline enforces

**1. Never clip — or name — an unvoted blind match.** A blind replay hides model
identity on purpose (`workers.py`: *"blind mode: hide model identity in the
replay itself"*), because the vote is what moves the leaderboard. Posting
those identities spoils the only thing the benchmark measures.
`clip_pick.check_eligible()` raises `ClipRefused` unless the match id is in
the voted manifest (`--db` takes it from the database; file corpora take it
from `--voted`). The same rule covers *revealing*: putting a model name on a
blind replay is a reveal, so `names=` is refused without a vote.
`--allow-unvoted` exists to be *deliberately* wrong.

**2. Never let clip-making write into the canonical dataset.** Rendering
runs no matches, so this is free — keep it that way. If you ever want a
fresher fight for a clip, run it into a scratch `STICKBLADE_DATA_DIR`;
auto-run matches landing in the real store would inflate match counts,
data-quality labels and the published dataset.

A third, softer rule: **every number on screen comes from the replay**. The
headline is assembled from beats (`clip_pick.headline`), not generated. The
LLM commenter (`brains.commentator_roast`) is deliberately *not* wired in.
A benchmark whose selling point is reproducibility cannot ship a caption
that invents "1 HP comeback" the clip does not show. If you add LLM polish
later, keep it to the wording and keep the numbers templated.

## Framing: why the camera moves

The arena is 1280×720 and a fighter is ~130 world units tall. Fitting the
whole arena into a 1080-wide vertical frame makes fighters ~110 px on a
1920 px canvas — 6% of the picture. So the camera solves a zoom per frame:

```
s = clamp(min(vw / (bbox_w + 2·pad), vh / (bbox_h + 2·pad)), 1.05, 5.6)
```

`bbox` is the bounding box of both fighters' bodies (+58 units of padding).
The zoom is therefore almost always **width-limited**: two fighters 250
units apart give `s ≈ 2.9`, i.e. fighters around 30–45% of the frame height.
The floor line is anchored at 86% of the viewport and the zoom happens
around that anchor, so the ground never drifts and the shot reads as a
stage rather than a floating arena. Panning is clamped to the arena walls.
Values ease toward their target with a 0.2 s time constant, so a turn change
reads as a slow push-in, not a cut.

When the two are further apart than `CAM_MAX_SPREAD` (330 units) — a bow
exchange, a retreat — no zoom can keep both legible, so the camera follows
the fighter nearest to its current centre and lets the other leave frame
until they close in. That is what a fight camera does; the alternative was
two 110 px stick figures in a mostly empty frame. On the end card the camera
re-targets the winner for a hero shot, for the same reason.

Because the zoom is width-limited, a wide frame always has sky above the
action. That space shows the **decisions for the current turn**
(`meta.action_log`), which is real content rather than decoration.

## Sound

`clip_sfx.py` mirrors the browser player's WebAudio recipe (`tone` /
`noiseBurst` / `sfxHit` / `sfxLethal` / `sfxWin`) in numpy: every `hit` and
`clash` event becomes a clang at its frame's clip time, sharp hits sound wet,
lethal hits get a chime and a low boom, and the win stinger lands with the
end card. Determinism comes from seeding the noise generator with the match
id, so re-rendering gives byte-identical audio.

No music bed. It would need a licence, and API publishing cannot attach
platform audio anyway — if you want music, post manually and pick it in the
app.

## Encoding

Raw RGB is piped straight into ffmpeg: `libx264`, `yuv420p`, CRF 21,
1080×1920, 30 fps, AAC 160 kbps mono, `+faststart`. A 15 s clip is ~2 MB.
`ffmpeg` is used from `PATH` first, then `imageio-ffmpeg`'s static binary;
if neither exists the tool says so and offers `--frames-only`.

## Publishing

Not implemented on purpose — the first twenty captions deserve a human read,
and Meta's app review is a multi-week lead time that should not block the
tooling. What it takes when you want it:

1. Instagram account → **Business or Creator**, linked to a Facebook Page,
   plus a Meta developer app. `instagram_content_publish` works in dev mode
   for accounts that hold a role on the app; general use needs app review.
2. Host the MP4 at a **public HTTPS URL** (Meta fetches it): an S3/R2 bucket,
   or a public Supabase Storage bucket, which is the smallest step from here
   since `storage_supabase.py` already exists.
3. `POST /{ig-user-id}/media` with `media_type=REELS&video_url=…&caption=…`
   → poll the container's `status_code` until `FINISHED` → `POST
   /{ig-user-id}/media_publish`.
4. Long-lived tokens last 60 days and must be re-exchanged before expiry; keep
   them in repo secrets, never in the repo.
5. Limits worth knowing: 50 API-published posts / 24 h on Instagram; YouTube
   Shorts costs 1600 of the 10 000 daily quota units per upload; the X API's
   media upload sits behind a paid tier, so cross-post to X by hand.
6. Scheduled GitHub Actions are disabled after 60 days of repository
   inactivity — a "post daily" cron needs a watchdog.

## Gotchas

- **pymunk is not needed** for clips; **pygame is** (it draws). numpy is
  needed for audio; ffmpeg for video.
- Fonts: the renderer looks for DejaVu (Linux), Liberation, Arial (macOS /
  Windows) and falls back to pygame's built-in font. Brand webfonts
  (`@fontsource/inter`, `rajdhani`) ship as `.woff2`, which pygame cannot
  read; converting them to TTF is a deliberate, separate step.
- **Never call `pygame.quit()` mid-process.** The font cache holds `Font`
  objects and using one after re-init segfaults the interpreter; the module
  initialises once and leaves it alone.
- Body order, limb sizes and weapon geometry are mirrored from
  `stickblade-web/public/player.js` (itself mirrored from `weapons.py`).
  If limb geometry changes, change both and compare one rendered frame.
- Clips are ~1.5–3 MB. `clips/` is gitignored — rendered media is an
  artifact, not source.
