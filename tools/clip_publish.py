"""Publish rendered clips to Instagram — the last step of the clip pipeline.

`clip_make.py` renders an MP4 plus its caption. Instagram cannot be handed a
file: Meta fetches the video from a URL, so publishing is three moves —

    1. put the MP4 somewhere publicly readable over HTTPS,
    2. POST /{ig-user-id}/media  (media_type=REELS)  → container id,
    3. poll the container until FINISHED, then POST /{ig-user-id}/media_publish.

This module does those three and keeps a ledger so a re-run never re-posts.
It talks to the Graph API with urllib only, so the clip pipeline keeps its
one-package dependency list and the tests can run against a local stub.

Credentials (never in the repo):

    IG_USER_ID        Instagram *Business* account id (not the @handle)
    IG_ACCESS_TOKEN   long-lived user token with instagram_content_publish
    SUPABASE_URL      project url, reused from stickblade/runtime.py
    SUPABASE_KEY      service-role key
    CLIP_BUCKET       public Storage bucket for the MP4s (default "clips")

Anything that is missing is reported by `--check` before a single upload.

Usage:

    python tools/clip_publish.py --check                  # is the setup usable?
    python tools/clip_publish.py --dry-run                # what would go out?
    python tools/clip_publish.py --limit 1                # post one clip
    python tools/clip_publish.py clips/a.mp4 --auto --limit 1

`--auto` is what makes it unattended; without it the tool shows the caption
and waits for a y/n. Any run without a TTY and without `--auto` refuses.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.facebook.com"
DEFAULT_API_VERSION = "v23.0"

CAPTION_MAX = 2200          # Instagram caption limit
HASHTAG_MAX = 30            # more than this and Instagram drops the extras
REELS_MIN_S = 3.0
REELS_MAX_S = 900.0

# Graph error codes worth retrying: rate limits and transient server trouble.
RETRY_STATUS = (429, 500, 502, 503, 504)
RETRY_CODES = (1, 2, 4, 17, 32, 341, 613)


class PublishError(RuntimeError):
    """Anything that stops a post: missing credentials, bad caption, API error."""


# --------------------------------------------------------------- transport
def _decode(body):
    try:
        return json.loads(body.decode("utf-8") or "{}")
    except (ValueError, AttributeError):
        return {}


def _graph_message(payload, fallback=""):
    """Pull the human sentence out of either dialect.

    The Graph API nests it in `error.message`; Supabase Storage returns
    `{"statusCode": ..., "error": "..."}` or a bare `message`.
    """
    if not isinstance(payload, dict):
        return fallback
    err = payload.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or ""
        code = err.get("code")
        sub = err.get("error_subcode")
        extra = ",".join(str(x) for x in (code, sub) if x is not None)
        return f"{msg} ({extra})" if extra else msg
    if isinstance(err, str) and err:
        return err
    return payload.get("message") or fallback


def _error_code(payload):
    err = payload.get("error") if isinstance(payload, dict) else None
    return err.get("code") if isinstance(err, dict) else None


def http(method, url, *, params=None, body=None, headers=None, timeout=60,
         retries=3, backoff=1.5, sleep=time.sleep, log=None):
    """Small JSON/HTTP helper with the retries the Graph API needs.

    GET params go in the query string, POST params in a form-encoded body —
    which is what both the Graph API and Supabase Storage accept.
    """
    headers = dict(headers or {})
    data = None
    if params and method.upper() == "GET":
        sep = "&" if urllib.parse.urlparse(url).query else "?"
        url = url + sep + urllib.parse.urlencode(params)
    elif params:
        data = urllib.parse.urlencode(params).encode("utf-8")
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif body is not None:
        data = body if isinstance(body, bytes) else body.encode("utf-8")

    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _decode(r.read()), r.status
        except urllib.error.HTTPError as e:
            payload = _decode(e.read())
            msg = _graph_message(payload, e.reason or "")
            retryable = (e.code in RETRY_STATUS
                         or _error_code(payload) in RETRY_CODES)
            if retryable and attempt <= retries:
                if log:
                    log(f"  … {e.code} {msg[:80]} — retry {attempt}/{retries}")
                sleep(backoff ** attempt)
                continue
            raise PublishError(f"{method} {url} → HTTP {e.code}: {msg}") from None
        except urllib.error.URLError as e:
            if attempt <= retries:
                if log:
                    log(f"  … network error ({e.reason}) — retry {attempt}/{retries}")
                sleep(backoff ** attempt)
                continue
            raise PublishError(f"{method} {url} → {e.reason}") from None


def head_ok(url, timeout=30):
    """Is `url` publicly fetchable right now? Meta will fetch it too."""
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except urllib.error.URLError as e:
        return False, str(e.reason)


# ---------------------------------------------------------------- hosting
class BaseUrlHost:
    """The MP4s are already served from `base` (S3, R2, nginx, a Space…)."""

    def __init__(self, base, verify=True):
        self.base = base.rstrip("/") + "/"
        self.verify = verify

    def upload(self, path, name=None):
        return self.base + urllib.parse.quote(name or os.path.basename(path))


class SupabaseHost:
    """Upload to a public Supabase Storage bucket — one step from what we have.

    The bucket must be public; a private bucket returns 400 here and a
    confusing "media upload failed" from Instagram twenty seconds later, so
    `upload()` checks the public URL straight away.
    """

    def __init__(self, url, key, bucket="clips", prefix="clips", verify=True,
                 timeout=180, log=None):
        self.url = url.rstrip("/")
        self.key = key
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.verify = verify
        self.timeout = timeout
        self.log = log or (lambda _m: None)

    def object_name(self, path, name=None):
        base = name or os.path.basename(path)
        return f"{self.prefix}/{base}" if self.prefix else base

    def public_url(self, object_name):
        return (f"{self.url}/storage/v1/object/public/{self.bucket}/"
                f"{urllib.parse.quote(object_name)}")

    def upload(self, path, name=None):
        object_name = self.object_name(path, name)
        with open(path, "rb") as fh:
            payload = fh.read()
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "video/mp4",
            "x-upsert": "true",
            "Cache-Control": "public, max-age=31536000",
        }
        if self.log:
            self.log(f"  uploading {len(payload) / 1e6:.1f} MB → "
                     f"{self.bucket}/{object_name}")
        http("POST", f"{self.url}/storage/v1/object/{self.bucket}/"
                     f"{urllib.parse.quote(object_name)}",
             body=payload, headers=headers, timeout=self.timeout)
        url = self.public_url(object_name)
        if self.verify:
            ok, detail = head_ok(url)
            if not ok:
                raise PublishError(
                    f"uploaded, but {url} is not publicly readable ({detail}). "
                    f"Make the '{self.bucket}' bucket public in Supabase → "
                    f"Storage (or set --no-verify if you know it resolves).")
            if "video" not in detail.lower():
                self.log(f"  warning: content-type is {detail!r}, expected video/mp4")
        return url


def make_host(args, log=print):
    """Pick the hosting backend from flags first, then the environment."""
    if args.public_base:
        return BaseUrlHost(args.public_base, verify=not args.no_verify)
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_KEY", "").strip()
    if not (url and key):
        raise PublishError(
            "no host for the MP4s: set SUPABASE_URL + SUPABASE_KEY (a public "
            "bucket named by CLIP_BUCKET, default 'clips'), or pass "
            "--public-base https://where/your/mp4s/are/ to say they are "
            "already published. Meta fetches the video itself, so a local "
            "path cannot be used.")
    return SupabaseHost(url, key,
                        bucket=args.bucket or os.environ.get("CLIP_BUCKET", "clips"),
                        prefix=args.object_prefix,
                        verify=not args.no_verify, log=log)


# ------------------------------------------------------------ graph client
class Instagram:
    """The three Graph calls that matter, plus the two that keep us honest."""

    def __init__(self, token, user_id, api_version=DEFAULT_API_VERSION,
                 base=None, timeout=120, retries=3, sleep=time.sleep,
                 log=None):
        if not token:
            raise PublishError("IG_ACCESS_TOKEN is not set")
        if not user_id:
            raise PublishError("IG_USER_ID is not set (the numeric Instagram "
                               "business account id, not the @handle)")
        self.token = token
        self.user_id = str(user_id)
        self.base = f"{(base or GRAPH).rstrip('/')}/{api_version}"
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep
        self.log = log or (lambda _m: None)

    def _call(self, method, path, **params):
        params = {k: v for k, v in params.items() if v is not None}
        params["access_token"] = self.token
        payload, _ = http(method, f"{self.base}/{path.lstrip('/')}",
                          params=params, timeout=self.timeout,
                          retries=self.retries, sleep=self.sleep, log=self.log)
        return payload

    # --- read-only ------------------------------------------------------
    def whoami(self):
        return self._call("GET", self.user_id,
                          fields="username,name,followers_count,media_count")

    def quota(self):
        """Posts used in the rolling 24 h window + the cap (50 by default)."""
        payload = self._call("GET", f"{self.user_id}/content_publishing_limit",
                             fields="quota_usage,config")
        rows = payload.get("data") or []
        if not rows:
            return {"usage": None, "total": None}
        row = rows[0]
        cfg = row.get("config") or {}
        return {"usage": row.get("quota_usage"), "total": cfg.get("quota_total")}

    def token_info(self):
        """Validity + expiry of the token itself. 60-day tokens just… stop."""
        payload = self._call("GET", "debug_token",
                             input_token=self.token, fields="expires_at,is_valid")
        return payload.get("data") or {}

    def status(self, container_id):
        payload = self._call("GET", container_id, fields="status_code,status")
        return payload.get("status_code") or payload.get("status") or "UNKNOWN"

    def permalink(self, media_id):
        try:
            payload = self._call("GET", media_id, fields="permalink")
            return payload.get("permalink") or ""
        except PublishError:
            return ""       # cosmetic: never fail a post over the URL

    # --- write ----------------------------------------------------------
    def create_container(self, video_url, caption, share_to_feed=True,
                         thumb_offset=None):
        payload = self._call("POST", f"{self.user_id}/media",
                             media_type="REELS",
                             video_url=video_url,
                             caption=caption,
                             share_to_feed="true" if share_to_feed else "false",
                             thumb_offset=thumb_offset)
        cid = payload.get("id")
        if not cid:
            raise PublishError(f"Instagram returned no container id: {payload}")
        return cid

    def wait_ready(self, container_id, timeout=600, interval=5.0):
        """Meta transcodes asynchronously; publishing before FINISHED fails."""
        started = time.time()
        while True:
            state = self.status(container_id)
            if state == "FINISHED":
                return state
            if state in ("ERROR", "EXPIRED"):
                raise PublishError(
                    f"Instagram could not process the video (container "
                    f"{container_id} → {state}). Usual causes: the URL is not "
                    f"public/reachable, the file is not H.264+AAC MP4, or it "
                    f"is outside the Reels duration/aspect limits.")
            if time.time() - started > timeout:
                raise PublishError(
                    f"container {container_id} still {state} after "
                    f"{timeout:.0f}s — raise --poll-timeout")
            if self.log:
                self.log(f"  container {container_id}: {state} "
                         f"({time.time() - started:.0f}s)")
            self.sleep(interval)

    def publish(self, container_id):
        payload = self._call("POST", f"{self.user_id}/media_publish",
                             creation_id=container_id)
        media_id = payload.get("id")
        if not media_id:
            raise PublishError(f"publish failed: {payload}")
        return media_id


# --------------------------------------------------------------- captions
def check_caption(text):
    """Refuse locally what Instagram would reject or silently mangle."""
    text = (text or "").strip()
    if not text:
        raise PublishError("empty caption — refusing to post a naked video")
    if len(text) > CAPTION_MAX:
        raise PublishError(f"caption is {len(text)} chars, Instagram allows "
                           f"{CAPTION_MAX} — trim it")
    tags = [w for w in text.split() if w.startswith("#")]
    if len(tags) > HASHTAG_MAX:
        raise PublishError(f"{len(tags)} hashtags, Instagram keeps the first "
                           f"{HASHTAG_MAX} — trim it")
    return text


def read_caption(mp4, explicit=None, caption_file=None):
    if explicit:
        return check_caption(explicit)
    path = caption_file or os.path.splitext(mp4)[0] + ".txt"
    if not os.path.exists(path):
        raise PublishError(f"no caption for {os.path.basename(mp4)} — expected "
                           f"{path} next to the MP4, or pass --caption")
    with open(path, encoding="utf-8") as fh:
        return check_caption(fh.read())


# ----------------------------------------------------------------- ledger
class PostLedger:
    """What has already been posted, keyed by clip, so re-runs are idempotent."""

    def __init__(self, path=None, posts=None):
        self.path = path
        self.posts = posts or []

    @classmethod
    def load(cls, path):
        if not path or not os.path.exists(path):
            return cls(path)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        posts = data.get("posts", data) if isinstance(data, dict) else data
        return cls(path, list(posts or []))

    def save(self):
        if not self.path:
            return
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"posts": self.posts}, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)

    def has(self, key):
        return any(p.get("clip") == key for p in self.posts)

    def add(self, entry):
        self.posts.append(entry)
        self.save()

    def count_within(self, hours):
        cutoff = time.time() - hours * 3600
        return sum(1 for p in self.posts if _ts(p.get("posted_at")) >= cutoff)

    def last_post_at(self):
        stamps = [_ts(p.get("posted_at")) for p in self.posts]
        stamps = [s for s in stamps if s]
        return max(stamps) if stamps else 0.0


def _ts(value):
    if not value:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        import datetime
        return datetime.datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _now_iso():
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")


def clip_key(path):
    return os.path.splitext(os.path.basename(path))[0]


# --------------------------------------------------------------- publish
def publish_clip(mp4, *, ig, host, ledger, caption=None, caption_file=None,
                 dry_run=False, force=False, share_to_feed=True,
                 thumb_offset=None, public_url=None, log=print):
    """Host → container → wait → publish, recording the result in the ledger."""
    key = clip_key(mp4)
    if ledger.has(key) and not force:
        prior = next(p for p in ledger.posts if p.get("clip") == key)
        log(f"skip {key}: already posted ({prior.get('media_id') or 'recorded'})"
            f" — pass --force to repost")
        return {"clip": key, "status": "skipped"}
    if not os.path.exists(mp4):
        raise PublishError(f"no such file: {mp4}")

    text = read_caption(mp4, explicit=caption, caption_file=caption_file)
    size = os.path.getsize(mp4)
    log(f"\n{key} · {size / 1e6:.1f} MB · {len(text)} chars of caption")

    if dry_run:
        log("  " + "\n  ".join(text.splitlines()))
        log("  --dry-run: nothing uploaded, nothing posted")
        return {"clip": key, "status": "dry-run", "caption": text}

    url = public_url or host.upload(mp4)
    log(f"  video url: {url}")
    cid = ig.create_container(url, text, share_to_feed=share_to_feed,
                              thumb_offset=thumb_offset)
    log(f"  container {cid}")
    ig.wait_ready(cid)
    media_id = ig.publish(cid)
    link = ig.permalink(media_id)
    entry = {
        "clip": key,
        "headline": text.splitlines()[0][:120],
        "caption_sha1": hashlib.sha1(text.encode("utf-8")).hexdigest()[:12],
        "video_url": url,
        "container_id": cid,
        "media_id": media_id,
        "permalink": link,
        "bytes": size,
        "source": os.path.abspath(mp4),
        "posted_at": _now_iso(),
    }
    ledger.add(entry)
    log(f"  posted: {link or media_id}")
    return dict(entry, status="posted")


def collect(args):
    """Clip paths to consider, best first (clip_make's ranking, if available)."""
    if args.targets:
        return [os.path.abspath(p) for p in args.targets]
    out = args.out_dir
    if not os.path.isdir(out):
        raise PublishError(f"no clips: {out} does not exist (render first, or "
                           f"pass the MP4 paths explicitly)")
    return [os.path.join(out, f) for f in sorted(os.listdir(out))
            if f.lower().endswith(".mp4")]


def confirm(clips, auto):
    if auto:
        return True
    if not sys.stdin.isatty():
        raise PublishError("not a terminal and --auto was not passed — "
                           "refusing to post unattended without an explicit "
                           "--auto. Use --dry-run to inspect instead.")
    print(f"\nAbout to publish {len(clips)} clip(s) to Instagram:")
    for c in clips:
        print(f"  - {os.path.basename(c)}")
    answer = input("Publish? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def check_setup(args, log=print):
    """`--check`: prove each link in the chain before touching a real post."""
    ok = True
    token = os.environ.get("IG_ACCESS_TOKEN", "").strip()
    user = os.environ.get("IG_USER_ID", "").strip()
    log(f"IG_ACCESS_TOKEN  {'set' if token else 'MISSING'}")
    log(f"IG_USER_ID      {user or 'MISSING'}")
    if token and user:
        ig = Instagram(token, user,
                       api_version=args.api_version or
                       os.environ.get("IG_API_VERSION", DEFAULT_API_VERSION))
        try:
            me = ig.whoami()
            log(f"  account        @{me.get('username', '?')} "
                f"({me.get('followers_count', '?')} followers)")
            q = ig.quota()
            log(f"  publishing     {q['usage']}/{q['total']} used in the last 24h")
            info = ig.token_info()
            if info.get("is_valid") is False:
                ok = False
                log("  token          INVALID — re-extend it in the Graph Explorer")
            elif info.get("expires_at"):
                days = (info["expires_at"] - time.time()) / 86400
                state = f"expires in {days:.0f} days"
                if days < 14:
                    state += " (re-extend now — this is the usual outage)"
                log(f"  token          {state}")
            else:
                log("  token          never expires (system user token)")
        except PublishError as e:
            ok = False
            log(f"  FAILED: {e}")
    else:
        ok = False

    try:
        host = make_host(args, log=lambda _m: None)
    except PublishError as e:
        ok = False
        log(f"host            MISSING: {e}")
    else:
        if isinstance(host, SupabaseHost):
            log(f"host            supabase bucket '{host.bucket}' "
                f"(prefix '{host.prefix or '-'}')")
            # A HEAD on the bucket's public root tells "public" from "private"
            # without writing a byte.
            probe = host.public_url(host.object_name("probe.mp4"))
            ok_public, detail = head_ok(probe)
            if ok_public or "404" in str(detail):
                log(f"  bucket public  yes (probe → {detail or 'no object'})")
            else:
                log(f"  bucket public  NO: probe {probe} → {detail}. "
                    f"Set the bucket to public in Supabase → Storage.")
                ok = False
        else:
            log(f"host            base url {host.base}")

    log(f"ledger          {args.ledger}")
    log("\nready — the only human step left is reading the caption"
        if ok else "\nnot ready — fix the MISSING/FAILED lines above")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Publish rendered clips to Instagram (Reels).")
    ap.add_argument("targets", nargs="*", help="MP4 paths (default: --out-dir)")
    ap.add_argument("--out-dir", default="clips")
    ap.add_argument("--caption", default=None, help="caption text for one clip")
    ap.add_argument("--caption-file", default=None,
                    help="caption file for one clip (default: <clip>.txt)")
    ap.add_argument("--ledger", default=os.path.join("clips", "posted.json"),
                    help="JSON of posts already made (idempotence)")
    ap.add_argument("--limit", type=int, default=1,
                    help="how many clips to post this run (default 1)")
    ap.add_argument("--daily-cap", type=int, default=25,
                    help="local guard, below Instagram's 50/24h")
    ap.add_argument("--min-gap-hours", type=float, default=0.0,
                    help="refuse to post again until this much time has passed")
    ap.add_argument("--bucket", default=None,
                    help="Supabase Storage bucket (default CLIP_BUCKET or 'clips')")
    ap.add_argument("--object-prefix", default=os.environ.get("CLIP_OBJECT_PREFIX",
                                                             "clips"))
    ap.add_argument("--public-base", default=os.environ.get("CLIP_PUBLIC_BASE") or None,
                    help="the MP4s are already served from this URL prefix")
    ap.add_argument("--video-url", default=None,
                    help="exact public URL for a single clip (skips upload)")
    ap.add_argument("--thumb-offset", type=int, default=1200,
                    help="ms into the video to use as the Reel cover")
    ap.add_argument("--no-share-to-feed", action="store_true",
                    help="keep the Reel off the main feed grid")
    ap.add_argument("--no-verify", action="store_true",
                    help="skip the public-URL check after upload")
    ap.add_argument("--poll-timeout", type=float, default=600.0)
    ap.add_argument("--api-version", default=None,
                    help=f"Graph API version (default {DEFAULT_API_VERSION})")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the caption and stop before uploading")
    ap.add_argument("--auto", action="store_true",
                    help="post without the interactive y/n (unattended runs)")
    ap.add_argument("--force", action="store_true", help="ignore the ledger")
    ap.add_argument("--check", action="store_true",
                    help="verify credentials, bucket and ledger, then exit")
    a = ap.parse_args(argv)

    if a.check:
        return check_setup(a)

    ledger = PostLedger.load(a.ledger)
    if not a.force:
        used = ledger.count_within(24)
        if used >= a.daily_cap:
            print(f"{used} post(s) in the last 24h, local cap is {a.daily_cap} "
                  f"— stopping (Instagram's own limit is 50).", file=sys.stderr)
            return 1
        if a.min_gap_hours:
            gap = (time.time() - ledger.last_post_at()) / 3600
            if ledger.last_post_at() and gap < a.min_gap_hours:
                print(f"last post was {gap:.1f}h ago, --min-gap-hours is "
                      f"{a.min_gap_hours:g} — not posting yet", file=sys.stderr)
                return 0

    clips = collect(a)
    if not clips:
        print(f"nothing to publish in {a.out_dir}", file=sys.stderr)
        return 2
    clips = clips[:max(1, a.limit)]

    try:
        if not confirm(clips, a.auto):
            print("aborted — nothing posted")
            return 0
    except PublishError as e:
        print(e, file=sys.stderr)
        return 1

    if a.dry_run:
        host = None
        ig = None
    else:
        ig = Instagram(
            os.environ.get("IG_ACCESS_TOKEN", "").strip(),
            os.environ.get("IG_USER_ID", "").strip(),
            api_version=a.api_version or os.environ.get("IG_API_VERSION",
                                                        DEFAULT_API_VERSION),
            retries=3)
        host = make_host(a)

    posted, failed = [], []
    for i, mp4 in enumerate(clips):
        try:
            res = publish_clip(
                mp4, ig=ig, host=host, ledger=ledger,
                caption=a.caption if len(clips) == 1 else None,
                caption_file=a.caption_file if len(clips) == 1 else None,
                dry_run=a.dry_run, force=a.force,
                share_to_feed=not a.no_share_to_feed,
                thumb_offset=a.thumb_offset,
                public_url=a.video_url if len(clips) == 1 else None)
            posted.append(res)
            if res.get("status") == "posted" and i + 1 < len(clips):
                time.sleep(2.0)      # be gentle between consecutive posts
        except PublishError as e:
            failed.append((mp4, str(e)))
            print(f"FAILED {os.path.basename(mp4)}: {e}", file=sys.stderr)

    done = [p for p in posted if p.get("status") == "posted"]
    print(f"\n{len(done)} posted, {len(posted) - len(done)} skipped/dry-run, "
          f"{len(failed)} failed")
    if done and not a.dry_run:
        q = None
        try:
            q = ig.quota()
        except PublishError:
            pass
        if q:
            print(f"publishing quota used: {q['usage']}/{q['total']} in 24h")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
