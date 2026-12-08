"""Publishing tests — a stub Graph API, so nothing leaves the machine.

The interesting failure modes of an Instagram publisher are not "does the
happy path work"; they are retries, error translation, idempotence and the
guards that stop a bad batch. Those are what these tests pin down, against a
real HTTP server on 127.0.0.1 that speaks the Graph dialect.
"""
import json
import os
import sys
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))), "tools"))

import clip_publish  # noqa: E402
from clip_publish import (Instagram, PostLedger, PublishError, SupabaseHost,  # noqa: E402
                          check_caption, make_host, publish_clip)


# --------------------------------------------------------------- stub API
class Stub:
    """A tiny Graph API. State is plain dicts so a test can bend one field."""

    def __init__(self):
        self.calls = []                 # (method, path, params)
        self.statuses = deque()         # queued container statuses
        self.default_status = "FINISHED"
        self.publish_id = "1789"
        self.fail_next = {}             # path fragment -> [status, body]
        self.private_bucket = False
        self.upload_bytes = 0
        self.permalink = "https://www.instagram.com/reel/abc/"

    def status_for(self, cid):
        return self.statuses.popleft() if self.statuses else self.default_status

    def ending(self, suffix):
        """Last call whose path ends with `suffix` (/media vs /media_publish)."""
        for method, path, params in reversed(self.calls):
            if urllib.parse.urlparse(path).path.endswith(suffix):
                return method, path, params
        return None

    def last(self, fragment):
        for method, path, params in reversed(self.calls):
            if fragment in path:
                return method, path, params
        return None


def _handler(stub):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, payload, headers=None):
            body = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _params(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            out = {k: v[0] for k, v in q.items()}
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                raw = self.rfile.read(length)
                out["_raw_bytes"] = len(raw)
                if raw[:1] in (b"{", b"["):
                    try:
                        out.update(json.loads(raw))
                    except ValueError:
                        pass
                elif raw[:1] not in (b"\x00",):
                    try:
                        out.update({k: v[0] for k, v in
                                    urllib.parse.parse_qs(raw.decode()).items()})
                    except (UnicodeDecodeError, ValueError):
                        pass
            return out

        def do_HEAD(self):
            if stub.private_bucket:
                return self._send(400, {"error": "bucket is private"})
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            params = self._params()
            stub.calls.append(("GET", self.path, params))
            frag = next((f for f in list(stub.fail_next) if f in self.path), None)
            if frag:
                code, payload = stub.fail_next.pop(frag)
                return self._send(code, payload)
            path = urllib.parse.urlparse(self.path).path
            if path.endswith("/debug_token"):
                return self._send(200, {"data": {
                    "is_valid": True,
                    "expires_at": int(time.time()) + 30 * 86400}})
            if path.endswith("/content_publishing_limit"):
                return self._send(200, {"data": [{"quota_usage": 3,
                                                  "config": {"quota_total": 50}}]})
            if path.rstrip("/").endswith("/1789"):
                return self._send(200, {"permalink": stub.permalink})
            if path.count("/") == 2 and path.split("/")[-1] == "ig123":
                return self._send(200, {"username": "stickblade", "id": "ig123",
                                        "followers_count": 120})
            return self._send(200, {"status_code": stub.status_for(path.split("/")[-1])})

        def do_POST(self):
            params = self._params()
            stub.calls.append(("POST", self.path, params))
            frag = next((f for f in list(stub.fail_next) if f in self.path), None)
            if frag:
                code, payload = stub.fail_next.pop(frag)
                return self._send(code, payload)
            path = urllib.parse.urlparse(self.path).path
            if "/storage/v1/object/" in path:
                # A service-role key may always write; what a private bucket
                # breaks is the *public read* the tool checks right after.
                stub.upload_bytes = params.get("_raw_bytes", 0)
                return self._send(200, {"Key": path.split("/storage/v1/object/")[-1]})
            if path.endswith("/media_publish"):
                if not params.get("creation_id"):
                    return self._send(400, {"error": {"message":
                                                      "creation_id required"}})
                return self._send(200, {"id": stub.publish_id})
            if path.endswith("/media"):
                return self._send(200, {"id": "container_1"})
            return self._send(404, {"error": {"message": "unknown endpoint"}})

    return Handler


@pytest.fixture()
def stub():
    s = Stub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(s))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    s.base = f"http://127.0.0.1:{server.server_address[1]}"
    s.server = server
    yield s
    server.shutdown()
    server.server_close()


@pytest.fixture()
def ig(stub):
    return Instagram("token", "ig123", api_version="v23.0", base=stub.base,
                     sleep=lambda _s: None)


@pytest.fixture()
def host(stub):
    return SupabaseHost(stub.base, "key", bucket="clips", prefix="clips",
                        verify=True, log=lambda _m: None)


@pytest.fixture()
def clip(tmp_path):
    p = tmp_path / "abc123abc123.mp4"
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 4096)
    (tmp_path / "abc123abc123.txt").write_text(
        "PRO FINDS THE SHARP EDGE\n\nPRO beat DUELIST in 5 turns.\n\n#LLM\n",
        encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------- caption
def test_check_caption_refuses_what_instagram_would_reject():
    with pytest.raises(PublishError, match="empty caption"):
        check_caption("   ")
    with pytest.raises(PublishError, match="2200"):
        check_caption("x" * 2201)
    with pytest.raises(PublishError, match="hashtags"):
        check_caption(" ".join(f"#t{i}" for i in range(31)))
    assert check_caption("  hello  ") == "hello"


def test_read_caption_prefers_explicit_then_the_sibling_file(clip, tmp_path):
    assert clip_publish.read_caption(clip, explicit="hand written") == "hand written"
    assert clip_publish.read_caption(clip).startswith("PRO FINDS")
    loner = tmp_path / "nofile.mp4"
    loner.write_bytes(b"x")
    with pytest.raises(PublishError, match="no caption"):
        clip_publish.read_caption(str(loner))


# ----------------------------------------------------------------- ledger
def test_ledger_is_idempotent_and_counts_the_rolling_window(tmp_path):
    path = str(tmp_path / "posted.json")
    led = PostLedger.load(path)
    assert not led.has("abc") and led.count_within(24) == 0

    led.add({"clip": "abc", "media_id": "1", "posted_at": clip_publish._now_iso()})
    again = PostLedger.load(path)
    assert again.has("abc") and again.count_within(24) == 1
    assert again.count_within(-1) == 0          # nothing in the future window


def test_ledger_accepts_a_bare_list_and_survives_a_missing_file(tmp_path):
    p = tmp_path / "posted.json"
    p.write_text(json.dumps([{"clip": "x", "posted_at": 0}]))
    assert PostLedger.load(str(p)).has("x")
    assert PostLedger.load(str(tmp_path / "nope.json")).posts == []


# ---------------------------------------------------------------- hosting
def test_supabase_upload_returns_a_public_url(stub, host, clip):
    url = host.upload(clip)
    assert url == f"{stub.base}/storage/v1/object/public/clips/clips/abc123abc123.mp4"
    method, path, params = stub.last("/storage/v1/object/clips/")
    assert method == "POST"
    assert params["_raw_bytes"] == os.path.getsize(clip)
    assert stub.last("/storage/v1/object/clips/") is not None


def test_upload_refuses_a_private_bucket_with_an_actionable_message(stub, host, clip):
    stub.private_bucket = True
    with pytest.raises(PublishError, match="bucket"):
        host.upload(clip)


def test_make_host_needs_supabase_or_a_base_url(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    args = type("A", (), {"public_base": None, "bucket": None,
                          "object_prefix": "clips", "no_verify": False})()
    with pytest.raises(PublishError, match="no host for the MP4s"):
        make_host(args)

    args.public_base = "https://cdn.example/clips"
    h = make_host(args)
    assert h.upload("/tmp/x.mp4") == "https://cdn.example/clips/x.mp4"


def test_make_host_prefers_supabase_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "svc")
    monkeypatch.setenv("CLIP_BUCKET", "clips2")
    args = type("A", (), {"public_base": None, "bucket": None,
                          "object_prefix": "clips", "no_verify": True})()
    h = make_host(args)
    assert isinstance(h, SupabaseHost) and h.bucket == "clips2"


# ---------------------------------------------------------------- graph
def test_instagram_requires_credentials():
    with pytest.raises(PublishError, match="IG_ACCESS_TOKEN"):
        Instagram("", "ig123")
    with pytest.raises(PublishError, match="IG_USER_ID"):
        Instagram("token", "")


def test_create_container_wait_and_publish(stub, ig):
    cid = ig.create_container("https://cdn/x.mp4", "hello", thumb_offset=1200)
    assert cid == "container_1"
    _, _, params = stub.ending("/media")
    assert params["media_type"] == "REELS"
    assert params["video_url"] == "https://cdn/x.mp4"
    assert params["share_to_feed"] == "true"
    assert params["access_token"] == "token"

    stub.statuses.extend(["IN_PROGRESS", "FINISHED"])
    assert ig.wait_ready(cid, interval=0) == "FINISHED"
    assert ig.publish(cid) == "1789"
    _, _, params = stub.ending("/media_publish")
    assert params["creation_id"] == "container_1"


def test_container_error_is_translated_into_advice(stub, ig):
    stub.statuses.append("ERROR")
    with pytest.raises(PublishError, match="could not process"):
        ig.wait_ready("container_1", interval=0)


def test_wait_ready_times_out_instead_of_hanging(stub, ig):
    stub.default_status = "IN_PROGRESS"
    with pytest.raises(PublishError, match="poll-timeout"):
        ig.wait_ready("container_1", timeout=0.05, interval=0.01)


def test_429_is_retried_and_then_succeeds(stub):
    stub.fail_next["/media"] = (429, {"error": {"message": "rate limited",
                                                "code": 4}})
    ig = Instagram("token", "ig123", base=stub.base, sleep=lambda _s: None)
    assert ig.create_container("https://cdn/x.mp4", "hi") == "container_1"


def test_graph_error_message_is_surfaced_once_retries_run_out(stub):
    stub.fail_next["/media"] = (400, {"error": {"message":
                                                "The video URL is invalid",
                                                "code": 100}})
    ig = Instagram("token", "ig123", base=stub.base, sleep=lambda _s: None)
    with pytest.raises(PublishError, match="video URL is invalid"):
        ig.create_container("https://cdn/x.mp4", "hi")


def test_quota_and_whoami_read_the_right_endpoints(stub, ig):
    assert ig.whoami()["username"] == "stickblade"
    assert ig.quota() == {"usage": 3, "total": 50}


# -------------------------------------------------------------- end to end
def test_publish_clip_runs_the_whole_chain_and_records_it(stub, ig, host, clip,
                                                          tmp_path):
    ledger = PostLedger.load(str(tmp_path / "posted.json"))
    res = publish_clip(clip, ig=ig, host=host, ledger=ledger,
                       thumb_offset=1200, log=lambda _m: None)

    assert res["status"] == "posted"
    assert res["media_id"] == "1789"
    assert res["permalink"] == "https://www.instagram.com/reel/abc/"
    assert res["video_url"].endswith("/clips/abc123abc123.mp4")

    _, _, container = stub.ending("/media")
    assert container["caption"].startswith("PRO FINDS THE SHARP EDGE")
    assert container["thumb_offset"] == "1200"

    saved = PostLedger.load(str(tmp_path / "posted.json"))
    assert saved.has("abc123abc123")
    assert saved.posts[0]["media_id"] == "1789"
    assert saved.posts[0]["caption_sha1"]          # sanity: provenance recorded


def test_a_second_run_skips_and_force_reposts(stub, ig, host, clip, tmp_path):
    ledger = PostLedger.load(str(tmp_path / "posted.json"))
    publish_clip(clip, ig=ig, host=host, ledger=ledger, log=lambda _m: None)
    posts = len([c for c in stub.calls
                 if urllib.parse.urlparse(c[1]).path.endswith("/media")])

    again = publish_clip(clip, ig=ig, host=host, ledger=ledger,
                         log=lambda _m: None)
    assert again["status"] == "skipped"
    assert len([c for c in stub.calls
                if urllib.parse.urlparse(c[1]).path.endswith("/media")]) == posts

    forced = publish_clip(clip, ig=ig, host=host, ledger=ledger, force=True,
                          log=lambda _m: None)
    assert forced["status"] == "posted"


def test_dry_run_uploads_and_posts_nothing(stub, ig, host, clip, tmp_path):
    ledger = PostLedger.load(str(tmp_path / "posted.json"))
    res = publish_clip(clip, ig=ig, host=host, ledger=ledger, dry_run=True,
                       log=lambda _m: None)
    assert res["status"] == "dry-run"
    assert not [c for c in stub.calls if c[0] == "POST"]
    assert PostLedger.load(str(tmp_path / "posted.json")).posts == []


def test_publish_clip_refuses_a_missing_file(ig, host, tmp_path):
    ledger = PostLedger.load(str(tmp_path / "posted.json"))
    with pytest.raises(PublishError, match="no such file"):
        publish_clip(str(tmp_path / "gone.mp4"), ig=ig, host=host,
                     ledger=ledger, log=lambda _m: None)


# -------------------------------------------------------------------- CLI
def _cli_args(stub, monkeypatch, tmp_path, **over):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "token")
    monkeypatch.setenv("IG_USER_ID", "ig123")
    monkeypatch.setenv("SUPABASE_URL", stub.base)
    monkeypatch.setenv("SUPABASE_KEY", "key")
    out = tmp_path / "clips"
    out.mkdir(exist_ok=True)
    argv = ["--out-dir", str(out), "--ledger", str(tmp_path / "posted.json"),
            "--no-verify", "--poll-timeout", "5"]
    for k, v in over.items():
        flag = "--" + k.replace("_", "-")
        argv.extend([flag] if v is True else [flag, str(v)])
    return argv


def test_cli_refuses_to_post_without_auto_when_stdin_is_not_a_tty(
        stub, tmp_path, monkeypatch, clip):
    monkeypatch.setattr(sys, "stdin", open(os.devnull))
    argv = _cli_args(stub, monkeypatch, tmp_path, api_version="v23.0")
    argv.insert(0, clip)
    assert clip_publish.main(argv) == 1


def test_cli_posts_one_clip_with_auto(stub, tmp_path, monkeypatch, clip):
    argv = _cli_args(stub, monkeypatch, tmp_path, auto=True, api_version="v23.0")
    argv.insert(0, clip)
    # Instagram() defaults to graph.facebook.com; point the CLI at the stub.
    monkeypatch.setattr(clip_publish, "GRAPH", stub.base)
    assert clip_publish.main(argv) == 0
    assert PostLedger.load(str(tmp_path / "posted.json")).has("abc123abc123")


def test_cli_stops_at_the_daily_cap(stub, tmp_path, monkeypatch, clip):
    led = PostLedger(str(tmp_path / "posted.json"),
                     [{"clip": f"old{i}", "posted_at": clip_publish._now_iso()}
                      for i in range(3)])
    led.save()
    monkeypatch.setattr(sys, "stdin", open(os.devnull))
    argv = _cli_args(stub, monkeypatch, tmp_path, auto=True, daily_cap=3)
    argv.insert(0, clip)
    assert clip_publish.main(argv) == 1
    assert not stub.calls


def test_cli_min_gap_holds_back_a_second_post(stub, tmp_path, monkeypatch, clip):
    led = PostLedger(str(tmp_path / "posted.json"),
                     [{"clip": "old", "posted_at": clip_publish._now_iso()}])
    led.save()
    argv = _cli_args(stub, monkeypatch, tmp_path, auto=True, min_gap_hours=6)
    argv.insert(0, clip)
    assert clip_publish.main(argv) == 0          # not an error, just early
    assert not stub.calls
    assert PostLedger.load(str(tmp_path / "posted.json")).count_within(24) == 1


def test_check_reports_missing_credentials(monkeypatch, capsys):
    for var in ("IG_ACCESS_TOKEN", "IG_USER_ID", "SUPABASE_URL", "SUPABASE_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(clip_publish, "head_ok", lambda *a, **k: (False, "x"))
    monkeypatch.setattr(sys, "argv", ["clip_publish.py"])
    code = clip_publish.main(["--check"])
    out = capsys.readouterr().out
    assert code == 1
    assert "MISSING" in out and "not ready" in out


def test_check_says_ready_when_everything_resolves(stub, monkeypatch, capsys):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "token")
    monkeypatch.setenv("IG_USER_ID", "ig123")
    monkeypatch.setenv("SUPABASE_URL", stub.base)
    monkeypatch.setenv("SUPABASE_KEY", "key")
    monkeypatch.setattr(clip_publish, "GRAPH", stub.base)
    monkeypatch.setitem(os.environ, "CLIP_BUCKET", "clips")
    code = clip_publish.main(["--check", "--ledger",
                              os.path.join("/tmp", "check_ledger.json")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "@stickblade" in out and "3/50" in out and "ready" in out
    assert "expires in 30 days" in out


def test_check_warns_when_the_token_is_about_to_expire(stub, monkeypatch, capsys):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "token")
    monkeypatch.setenv("IG_USER_ID", "ig123")
    monkeypatch.setenv("CLIP_PUBLIC_BASE", "https://cdn.example/clips")
    monkeypatch.setattr(clip_publish, "GRAPH", stub.base)
    real_time = clip_publish.time.time
    expires = int(real_time()) + 5 * 86400

    def short_token(self_, *_a, **_k):
        return {"is_valid": True, "expires_at": expires}
    monkeypatch.setattr(Instagram, "token_info", short_token)

    clip_publish.main(["--check", "--ledger", "/tmp/led.json"])
    out = capsys.readouterr().out
    assert "expires in 5 days" in out and "re-extend now" in out


def test_cli_reports_failure_per_clip_and_continues(stub, tmp_path, monkeypatch,
                                                    clip, capsys):
    stub.fail_next["/media"] = (400, {"error": {"message": "boom",
                                                "code": 100}})
    monkeypatch.setattr(clip_publish, "GRAPH", stub.base)
    argv = _cli_args(stub, monkeypatch, tmp_path, auto=True, api_version="v23.0")
    argv.insert(0, clip)
    assert clip_publish.main(argv) == 1
    assert "FAILED" in capsys.readouterr().err
