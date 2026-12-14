#!/usr/bin/env python3
"""verify_models.py — live-probe every rostered model for liveness.

Reads ARENA_MODELS from stickblade/config.py and checks each id against its
provider catalog:

* OpenRouter ids (contain '/', not a 'groq:' prefix) -> GET
  openrouter.ai/api/v1/models  (no auth, no quota)
* ``groq:`` ids -> GET api.groq.com/openai/v1/models  (needs GROQ_API_KEY)
* ``mock:`` / ``bot:`` ids -> skipped (no API by design)

Default mode is catalog-only: free, burns no quota, and catches the exact
failure mode documented in config.py's removal ledger — a slug OpenRouter
retired from the free tier (404 "unavailable for free"), which otherwise
costs every default match ~20s of retry-ladder time before a buddy swap.

``--live`` additionally sends a 1-token completion per model to prove the
slug still *serves*. Caveats: ``:free`` completions count against the
account's free quota (50/day, or 1,000/day after $10 lifetime credits —
failed attempts count too), and HTTP 429 counts as THROTTLED, i.e. alive
but rate-limited (the retry loop treats that as a working state).

Exit codes: 0 = every probed id OK, 1 = at least one DEAD, 2 = could not
reach a provider (indeterminate — do not treat as a pass).

Usage (from the repository root):
    python tools/verify_models.py
    python tools/verify_models.py --live
    python tools/verify_models.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Engine lives as flat modules importing each other by bare name (see
# tests/conftest.py) — same bootstrap here.
sys.path.insert(0, os.path.join(_ROOT, "stickblade"))

import config as C  # noqa: E402  (path setup first)

ARENA_MODELS = C.ARENA_MODELS

OR_MODELS_URL = "https://openrouter.ai/api/v1/models"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"

# HTTP statuses that mean "the slug exists and is reachable".
ALIVE_STATUSES = {200, 201}
THROTTLED_STATUSES = {429, 503}


def _request(url: str, *, headers: dict | None = None, payload: dict | None = None,
             timeout: float = 20.0):
    """GET/POST JSON. Returns (status, parsed_body_or_None)."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode(errors="replace")
            return resp.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a body
        body = exc.read().decode(errors="replace")
        try:
            return exc.code, (json.loads(body) if body else None)
        except json.JSONDecodeError:
            return exc.code, None
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None  # unreachable


def _or_catalog() -> set[str]:
    """All model ids OpenRouter currently serves (including :free variants)."""
    status, body = _request(OR_MODELS_URL)
    if status == 0:
        raise ConnectionError("openrouter.ai unreachable")
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"openrouter models API -> HTTP {status}")
    return {m.get("id", "") for m in body.get("data", [])}


def _groq_catalog() -> set[str] | None:
    """Groq model ids, or None when no key is configured."""
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    status, body = _request(GROQ_MODELS_URL, headers={"Authorization": f"Bearer {key}"})
    if status == 0:
        raise ConnectionError("api.groq.com unreachable")
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"groq models API -> HTTP {status}")
    return {m.get("id", "") for m in body.get("data", [])}


def _live_probe_openrouter(model_id: str) -> str:
    """1-token completion against an OpenRouter id -> ALIVE/THROTTLED/DEAD."""
    key = os.environ.get("OPENROUTER_API_KEY", "")
    status, _ = _request(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"} if key else {},
        payload={
            "model": model_id,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        },
        timeout=30.0,
    )
    if status in ALIVE_STATUSES:
        return "ALIVE"
    if status in THROTTLED_STATUSES:
        return "THROTTLED"
    return "DEAD"


def _live_probe_groq(model_id: str) -> str:
    key = os.environ.get("GROQ_API_KEY", "")
    status, _ = _request(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        payload={
            "model": model_id,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        },
        timeout=30.0,
    )
    if status in ALIVE_STATUSES:
        return "ALIVE"
    if status in THROTTLED_STATUSES:
        return "THROTTLED"
    return "DEAD"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true",
                        help="send a 1-token completion per model (burns free quota)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    try:
        or_catalog = _or_catalog()
    except ConnectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    groq_catalog: set[str] | None
    try:
        groq_catalog = _groq_catalog()
    except ConnectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    results: list[dict] = []
    for model_id, label in sorted(ARENA_MODELS.items()):
        if model_id.startswith(("mock:", "bot:")):
            status = "SKIP"
            detail = "no API by design"
        elif model_id.startswith("groq:"):
            bare = model_id[len("groq:"):]
            if groq_catalog is None:
                status, detail = "NOKEY", "set GROQ_API_KEY to check Groq ids"
            elif bare not in groq_catalog:
                status, detail = "DEAD", "absent from Groq catalog"
            else:
                status, detail = "LISTED", "in Groq catalog"
                if args.live:
                    status, detail = _live_probe_groq(bare), "live probe"
        else:
            if model_id not in or_catalog:
                status, detail = "DEAD", "absent from OpenRouter catalog (404 when served)"
            else:
                status, detail = "LISTED", "in OpenRouter catalog"
                if args.live:
                    status, detail = _live_probe_openrouter(model_id), "live probe"
        results.append({"id": model_id, "name": label, "status": status, "detail": detail})

    dead = [r for r in results if r["status"] == "DEAD"]
    unreachable = [r for r in results if r["status"] == "ERROR"]

    if args.json:
        print(json.dumps({"results": results, "dead": len(dead)}, indent=2))
    else:
        width = max(len(r["id"]) for r in results)
        print(f"{'MODEL':<{width}}  {'STATUS':<10} DETAIL")
        for r in results:
            print(f"{r['id']:<{width}}  {r['status']:<10} {r['detail']}")
        print(f"\n{len(results)} rostered, {len(dead)} DEAD, "
              f"{sum(1 for r in results if r['status'] == 'LISTED')} listed, "
              f"{sum(1 for r in results if r['status'] == 'SKIP')} skipped")
        if dead:
            print("\nDEAD ids must be removed from ARENA_MODELS, _BUDDY_POOLS and",
                  "stickblade-web/lib/models.js — see the removal ledger in",
                  "stickblade/config.py before editing.")

    if unreachable:
        return 2
    return 1 if dead else 0


if __name__ == "__main__":
    sys.exit(main())
