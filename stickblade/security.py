"""Security layer for the arena server: rate limiting, spend protection,
queue caps. Zero external dependencies (in-memory sliding windows) — right-
sized for a free-tier single-instance deployment.

All knobs are env vars (defaults in parentheses):
    RL_MATCHES_PER_HOUR   (50)   matches one IP may start per hour
    RL_VOTES_PER_HOUR     (100)  votes one IP may cast per hour
    RL_REQS_PER_MIN       (120)  any API requests per IP per minute
    MAX_QUEUE             (10)   pending sims before new matches are rejected
    MAX_MATCHES_PER_DAY   (300)  global daily cap (LLM spend ceiling)
    ALLOW_PAID_CUSTOM     (0)    1 = custom model ids may be paid models;
                                 default only ':free' / 'mock:' customs allowed
"""
import os
import hmac
import ipaddress
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

# Single-process admission is serialized with enqueue; workers are in-memory
# and deployment must run exactly one application worker per instance.
CREATION_LOCK = threading.RLock()


def _int_env(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


RL_MATCHES_PER_HOUR = _int_env("RL_MATCHES_PER_HOUR", 50)
RL_VOTES_PER_HOUR = _int_env("RL_VOTES_PER_HOUR", 100)
RL_REQS_PER_MIN = _int_env("RL_REQS_PER_MIN", 120)
MAX_QUEUE = _int_env("MAX_QUEUE", 10)
MAX_MATCHES_PER_DAY = _int_env("MAX_MATCHES_PER_DAY", 300)
ALLOW_PAID_CUSTOM = os.environ.get("ALLOW_PAID_CUSTOM", "0") == "1"
# Owner bypass: set ADMIN_TOKEN env var, send X-Admin-Token header to skip
# all rate limits (for testing your own arena without burning the budget).
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")


class SlidingWindow:
    """Per-key sliding-window counter. Memory-bounded by periodic pruning."""

    def __init__(self, limit, window_s):
        self.limit = limit
        self.window = window_s
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()
        self._last_prune = time.time()

    def allow(self, key, cost=1):
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if cost < 1 or len(q) + cost > self.limit:
                return False, int(q[0] + self.window - now) + 1 if q else int(self.window)
            q.extend([now] * cost)
            if now - self._last_prune > 600:        # prune dead IPs
                self._last_prune = now
                for k, old in list(self.hits.items()):
                    while old and old[0] <= now - self.window:
                        old.popleft()
                    if not old:
                        del self.hits[k]
            return True, 0


_match_rl = SlidingWindow(RL_MATCHES_PER_HOUR, 3600)
_vote_rl = SlidingWindow(RL_VOTES_PER_HOUR, 3600)
_req_rl = SlidingWindow(RL_REQS_PER_MIN, 60)
_daily_rl = SlidingWindow(MAX_MATCHES_PER_DAY, 86400)


def is_admin(request: Request) -> bool:
    return bool(request and ADMIN_TOKEN) and hmac.compare_digest(
        request.headers.get("x-admin-token", "").encode(), ADMIN_TOKEN.encode())


def require_admin(request: Request):
    if not is_admin(request):
        raise HTTPException(403, "administrator access required")


def client_ip(request: Request) -> str:
    """Socket peer by default; accept only a configured header from trusted CIDRs.

    TRUSTED_PROXY_CIDRS and TRUSTED_IP_HEADER must BOTH be configured.
    A header name is not authentication. TRUST_XFF alone is no longer sufficient.
    """
    peer = request.client.host if request.client else "unknown"
    header = os.environ.get("TRUSTED_IP_HEADER", "").lower()
    try:
        networks = [ipaddress.ip_network(n.strip()) for n in
                    os.environ.get("TRUSTED_PROXY_CIDRS", "").split(",") if n.strip()]
        trusted = any(ipaddress.ip_address(peer) in n for n in networks)
        value = request.headers.get(header, "") if header else ""
        if trusted and value:
            if header == "x-forwarded-for":
                # Walk from the authenticated socket toward the client;
                # never trust an attacker-supplied leftmost XFF element.
                chain = [ipaddress.ip_address(v.strip()) for v in value.split(",")]
                for address in reversed(chain):
                    if not any(address in network for network in networks):
                        return str(address)
                return str(chain[0])
            return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        pass
    return peer


def check_request(request: Request):
    if is_admin(request):
        return
    ok, retry = _req_rl.allow(client_ip(request))
    if not ok:
        raise HTTPException(429, f"too many requests; retry in {retry}s")


def check_match_allowed(request: Request, queue_size: int, cost=1, tournament_queue=0):
    if tournament_queue >= _int_env("MAX_TOURNAMENT_QUEUE", 2):
        raise HTTPException(503, "tournament queue is full")
    if is_admin(request):
        if queue_size + cost + tournament_queue * 7 > MAX_QUEUE:
            raise HTTPException(503, "arena is busy — try again in a minute")
        return
    ip = client_ip(request)
    if queue_size + cost + tournament_queue * 7 > MAX_QUEUE:
        raise HTTPException(503, "arena is busy — try again in a minute")
    # Reserve BOTH quotas, or neither. A per-IP denial must not burn the
    # global budget (which otherwise lets one client deny service to all).
    with CREATION_LOCK, _daily_rl.lock, _match_rl.lock:
        now = time.time()
        buckets = ((_daily_rl, "__global__"), (_match_rl, ip))
        for limiter, key in buckets:
            q = limiter.hits[key]
            while q and q[0] <= now - limiter.window:
                q.popleft()
            if cost < 1 or len(q) + cost > limiter.limit:
                detail = "daily match budget reached" if limiter is _daily_rl else "match limit reached"
                raise HTTPException(429, detail)
        for limiter, key in buckets:
            limiter.hits[key].extend([now] * cost)


def check_vote_allowed(request: Request):
    if is_admin(request):
        return
    ok, retry = _vote_rl.allow(client_ip(request))
    if not ok:
        raise HTTPException(429, f"vote limit reached; retry in {retry}s")


def check_model_spend_policy(model_id: str, roster: dict, byok: bool = False):
    """Restrict custom IDs without confusing BYOK with platform billing.

    Roster models return here and are authorized separately by the billing
    layer.  A request-scoped OpenRouter key may pay for a custom OpenRouter
    model directly; it must never authorize a Groq model through the server's
    Groq key.
    """
    if model_id in roster or model_id.startswith("mock:"):
        return
    if byok and "/" in model_id and not model_id.startswith("groq:"):
        return
    if ALLOW_PAID_CUSTOM:
        return
    if not model_id.endswith(":free"):
        raise HTTPException(
            400, "custom models must end in ':free' or use an OpenRouter BYOK key")


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}
