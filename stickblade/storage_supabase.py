"""Supabase storage backend — drop-in replacement for LocalStorage.

Activated automatically by server.py when these env vars are set:
    SUPABASE_URL  = https://<project>.supabase.co
    SUPABASE_KEY  = service_role key (Settings -> API). Keep it server-side only!

Setup (one time): run supabase_schema.sql in the Supabase SQL editor, and
create a private Storage bucket named 'replays'.

Implementation: talks straight to Supabase's PostgREST + Storage HTTP APIs
via httpx — no extra SDK dependency.
"""
import json
import os
import threading
import time
import uuid

import httpx

from billing import BillingError, InsufficientCredits

K_FACTOR = 32
START_ELO = 1000.0
BUCKET = "replays"


def _postgrest_quote(val: str) -> str:
    """Safely double-quote a PostgREST filter literal for use inside `or=(...)`."""
    s = str(val)
    if any(ch in s for ch in ("\x00", "\r", "\n")):
        raise ValueError("invalid control character in filter value")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class SupabaseStorage:
    def __init__(self, url=None, key=None):
        self.url = (url or os.environ["SUPABASE_URL"]).rstrip("/")
        self.key = key or os.environ["SUPABASE_KEY"]
        self.root = "arena_data"          # kept for turn-log file paths
        os.makedirs(self.root, exist_ok=True)
        self.http = httpx.Client(
            headers={
                "apikey": self.key,
                "Authorization": f"Bearer {self.key}",
            },
            timeout=30,
        )
    # ------------------------------------------------------------ helpers
    def _rest(self, method, table, params=None, body=None, prefer=None):
        headers = {"Content-Type": "application/json"}
        if prefer:
            headers["Prefer"] = prefer
        r = self.http.request(
            method, f"{self.url}/rest/v1/{table}",
            params=params, json=body, headers=headers)
        r.raise_for_status()
        return r.json() if r.content else None

    def _paged(self, table, params=None, limit=None):
        """Read stable pages to exhaustion, including server-capped short pages.

        No silent 10k/50k analytical ceilings. Failed/repeated pages fail
        closed rather than returning a plausible partial ranking. These
        reads are not a transaction snapshot; freeze writes for releases.
        """
        params = dict(params or {})
        params.pop("limit", None)
        params.pop("offset", None)
        params.setdefault("order", "id.asc")
        out, seen = [], set()
        while limit is None or len(out) < limit:
            size = 500 if limit is None else min(500, limit - len(out))
            batch = self._rest("GET", table, params={**params, "limit": str(size), "offset": str(len(out))})
            if not batch:
                break
            import hashlib
            signature = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).digest()
            if signature in seen:
                raise RuntimeError("repeated analytics page; refusing a partial result")
            seen.add(signature)
            out.extend(batch)
        return out if limit is None else out[:limit]

    def _votes_for_matches(self, mids):
        # Bound URL length as well as response size. Match ids are generated hex.
        out = []
        for start in range(0, len(mids), 100):
            out.extend(self._paged("votes", {"match_id": "in.(" + ",".join(mids[start:start+100]) + ")",
                                             "order": "created.asc,id.asc", "select": "id,match_id,created,choice,execution,entertainment,deserved,confidence,voter_tier"}))
        return out

    # ------------------------------------------------------------ matches
    def create_match(self, model_a, model_b, sharp, blind=True, weapon="sword",
                     mode="macro", arena="normal", blindfolded=False,
                     seed=None, match_length="full", max_turns=None,
                     fallback_policy="strict", match_id=None, billing=None,
                     return_info=False, byok_requested=False):
        """Create a match row, optionally with an atomic credit reservation."""
        from benchmark import (BENCHMARK_VERSION, PHYSICS_VERSION,
                               SPEC_FINGERPRINT, max_turns_for,
                               FALLBACK_POLICIES, DEFAULT_FALLBACK_POLICY,
                               MATCH_LENGTHS, DEFAULT_MATCH_LENGTH)
        from brains import PROMPT_VERSION
        mid = match_id or uuid.uuid4().hex[:12]
        ml = (match_length or DEFAULT_MATCH_LENGTH).lower()
        if ml not in MATCH_LENGTHS:
            ml = DEFAULT_MATCH_LENGTH
        pol = fallback_policy if fallback_policy in FALLBACK_POLICIES \
            else DEFAULT_FALLBACK_POLICY
        body = {
            "id": mid, "created": time.time(),
            "model_a": model_a, "model_b": model_b,
            "sharp": ",".join(sharp), "weapon": weapon,
            "mode": mode, "arena": arena, "blindfolded": bool(blindfolded),
            "status": "queued",
            "blind": bool(blind), "voted": False, "flip": False,
            "cancelled": False,
            "benchmark_version": BENCHMARK_VERSION,
            "physics_version": PHYSICS_VERSION,
            "prompt_version": str(PROMPT_VERSION),
            "spec_fingerprint": SPEC_FINGERPRINT,
            "seed": seed,
            "match_length": ml,
            "max_turns": int(max_turns) if max_turns else max_turns_for(ml),
            "fallback_policy": pol,
            "ranking_eligible": pol != "demo",
            "byok_requested": bool(byok_requested),
        }
        if billing is not None:
            result = self._billing_rpc("create_match_with_credits", {
                "p_match": body, "p_billing": billing,
            })
            if return_info:
                return result
            return result["match_id"]
        self._rest("POST", "matches", body=body)
        if return_info:
            return {"match_id": mid, "created": True}
        return mid

    def _billing_rpc(self, name: str, body: dict) -> dict:
        """Call a private billing RPC and translate only known safe errors."""
        try:
            result = self._rest("POST", f"rpc/{name}", body=body)
        except httpx.HTTPStatusError as exc:
            try:
                detail = exc.response.json()
            except ValueError:
                detail = {}
            message = str(detail.get("message") or detail.get("details") or exc)
            lowered = message.lower()
            if "insufficient_credits" in lowered or "insufficient credits" in lowered:
                raise InsufficientCredits() from exc
            if "authentication_required" in lowered:
                raise BillingError("paid match requires a verified Google identity",
                                   401, "authentication_required") from exc
            if "invalid_credit_quote" in lowered or "invalid_tournament_billing" in lowered:
                raise BillingError("invalid credit quote", 400,
                                   "invalid_credit_quote") from exc
            if "idempotency_conflict" in lowered or "different match" in lowered:
                raise BillingError("idempotency key was used for a different match",
                                   409, "idempotency_conflict") from exc
            if "payment_conflict" in lowered or "conflicting payment" in lowered:
                raise BillingError("conflicting payment event", 409,
                                   "payment_conflict") from exc
            raise BillingError("billing database operation failed", 502,
                               "billing_storage_error") from exc
        if isinstance(result, list):
            result = result[0] if result else {}
        return result if isinstance(result, dict) else {"result": result}

    def ensure_profile(self, user_id: str, email: str | None = None,
                       verified: bool = False) -> dict:
        return self._billing_rpc("ensure_profile", {
            "p_user_id": user_id, "p_email": email, "p_verified": bool(verified),
        })

    def get_credit_balance(self, user_id: str) -> int:
        rows = self._rest("GET", "profiles", params={
            "id": f"eq.{user_id}", "select": "credits", "limit": "1",
        })
        return int(rows[0]["credits"]) if rows else 0

    def get_match_charge(self, mid: str) -> dict | None:
        rows = self._rest("GET", "match_charges", params={
            "match_id": f"eq.{mid}", "limit": "1",
        })
        return dict(rows[0]) if rows else None

    def settle_match_charge(self, mid: str, charged_cost: int) -> dict:
        return self._billing_rpc("settle_match_charge", {
            "p_match_id": mid, "p_charged_cost": int(charged_cost),
        })

    def record_credit_purchase(self, user_id: str, event_id: str,
                               checkout_session_id: str, pack_id: str,
                               amount_minor: int, currency: str,
                               credits: int) -> dict:
        return self._billing_rpc("record_credit_purchase", {
            "p_user_id": user_id, "p_event_id": event_id,
            "p_checkout_session_id": checkout_session_id, "p_pack_id": pack_id,
            "p_amount_minor": int(amount_minor), "p_currency": currency,
            "p_credits": int(credits),
        })

    def cancel_match(self, mid):
        """Mark a queued/running match cancelled (action-plan §13).

        Matches LocalStorage semantics: only queued/running matches can be
        cancelled; finished matches are immutable. Returns True only when a
        row was actually updated.
        """
        # Paid queued cancellations use one RPC so the match update and
        # full refund are atomic.  A transient charge-read failure must never
        # turn a paid cancellation into an unconditional PATCH.  The only
        # legacy fallback is for an explicitly absent billing schema, where
        # no match_charges rows can exist yet.
        legacy_missing_billing = False
        try:
            charge = self.get_match_charge(mid)
        except httpx.HTTPStatusError as exc:
            try:
                detail = exc.response.json() or {}
            except ValueError:
                detail = {}
            message = str(detail.get("message") or detail.get("details") or "").lower()
            # PGRST205 is only a schema-cache miss and can be transient; it
            # does not prove that no paid charge exists.  Only PostgreSQL's
            # definitive undefined-table error permits the legacy fallback.
            missing_table = (
                detail.get("code") == "42P01"
                and "match_charges" in message
            )
            if not missing_table:
                raise BillingError(
                    "could not verify match billing; cancellation was not performed",
                    502, "billing_storage_error") from exc
            legacy_missing_billing = True
            charge = None
        except Exception as exc:
            raise BillingError(
                "could not verify match billing; cancellation was not performed",
                502, "billing_storage_error") from exc
        if charge:
            result = self._billing_rpc("cancel_match", {"p_match_id": mid})
            if isinstance(result, dict) and "result" in result:
                return bool(result["result"])
            return bool(result)
        if legacy_missing_billing:
            # The table may be absent while an older deployment has no billing
            # RPC either.  Prefer the atomic RPC if it exists; only use the
            # legacy PATCH after a specific missing-function response.
            try:
                result = self._rest("POST", "rpc/cancel_match",
                                    body={"p_match_id": mid})
            except httpx.HTTPStatusError as exc:
                try:
                    detail = exc.response.json() or {}
                except ValueError:
                    detail = {}
                message = str(detail.get("message") or detail.get("details") or "").lower()
                missing_function = (
                    detail.get("code") in ("PGRST202", "42883")
                    or ("function" in message
                        and ("not found" in message or "does not exist" in message))
                )
                if not missing_function:
                    raise BillingError(
                        "could not cancel match safely; billing operation failed",
                        502, "billing_storage_error") from exc
            else:
                if isinstance(result, dict) and "result" in result:
                    return bool(result["result"])
                if isinstance(result, list) and result:
                    result = result[0]
                return bool(result.get("result") if isinstance(result, dict) else result)
        rows = self._rest(
            "PATCH", "matches",
            params={"id": f"eq.{mid}", "status": "in.(queued,running)"},
            body={"cancelled": True, "status": "error",
                  "error": "cancelled by user"},
            prefer="return=representation",
        )
        return bool(rows)

    def is_cancelled(self, mid):
        rows = self._rest(
            "GET", "matches",
            params={"id": f"eq.{mid}", "select": "cancelled", "limit": "1"},
        )
        return bool(rows and rows[0].get("cancelled"))

    def set_provenance(self, mid, prov: dict):
        """Persist outcome-side provenance (model/provider actually used,
        latency, fallback, invalid actions, ranking eligibility)."""
        if not prov:
            return
        import json as _json
        body = {
            "model_used_a": prov.get("model_used_a"),
            "model_used_b": prov.get("model_used_b"),
            "provider_used_a": prov.get("provider_used_a"),
            "provider_used_b": prov.get("provider_used_b"),
            "fallback_used": bool(prov.get("fallback_used")),
            "latency_ms_a": prov.get("latency_ms_a"),
            "latency_ms_b": prov.get("latency_ms_b"),
            "invalid_actions_a": int(prov.get("invalid_actions_a") or 0),
            "invalid_actions_b": int(prov.get("invalid_actions_b") or 0),
            "ranking_eligible": bool(prov.get("ranking_eligible", True)) and not prov.get("fallback_used"),
            **{k: int(prov.get(k) or 0) for k in (
                "prompt_tokens_a", "prompt_tokens_b", "completion_tokens_a",
                "completion_tokens_b", "api_calls_a", "api_calls_b")},
            "usage_complete_a": bool(prov.get("usage_complete_a",True)),
            "usage_complete_b": bool(prov.get("usage_complete_b",True)),
            "paid_calls_a": int(prov.get("paid_calls_a") or 0),
            "paid_calls_b": int(prov.get("paid_calls_b") or 0),
            # Distinguish real zero usage from an unrecorded legacy row.
            # Settlement must not mistake a crash before provenance persistence
            # for a completely free match.
            "billing_usage_recorded": True,
        }
        for k in ("models_used_a", "models_used_b"):
            if prov.get(k):
                try:
                    body[k] = _json.dumps(prov[k])
                except (TypeError, ValueError):
                    pass
        self._rest("PATCH", "matches", params={"id": f"eq.{mid}"}, body=body)

    def set_flip(self, mid, flip: bool):
        try:
            self._rest("PATCH", "matches", params={"id": f"eq.{mid}"},
                       body={"flip": bool(flip)})
        except Exception as exc:
            print(f"[storage] failed to persist flip for match {mid}: {exc}")
            raise RuntimeError(f"Failed to persist match flip state for {mid}: {exc}") from exc

    def set_status(self, mid, status, error=None):
        self._rest("PATCH", "matches", params={"id": f"eq.{mid}"},
                   body={"status": status, "error": error})

    def cleanup_stale_matches(self, error_msg="Server restarted while match was in progress"):
        """Fail stale rows/tournaments and settle their reservations safely.

        The RPCs are idempotent, so an interrupted cleanup can be retried on
        the next process start.  A failed settlement deliberately leaves that
        row queued/running for the next attempt instead of stranding a hold
        behind an error status.  Error rows with no usage marker fail closed;
        they are not blanket-refunded as though no provider call occurred.
        """
        from billing import finalize_match

        # Page both queries: a server-capped response must not hide a stale
        # match or an interrupted bracket that still owns credits.
        stale_rows = self._paged("matches", params={
            "status": "in.(queued,running)", "order": "id.asc",
        }) or []
        # Include done/error rows with an unfinished hold: finish_match can
        # commit just before a process crash, before settlement's finally.
        reserved_rows = self._paged("match_charges", params={
            "status": "eq.reserved", "select": "match_id,tournament_id",
            "order": "match_id.asc",
        }) or []
        active_tournaments = self._paged("tournaments", params={
            "status": "in.(queued,running)", "select": "id", "order": "id.asc",
        }) or []
        reserved = {row["match_id"]: row for row in reserved_rows}
        rows_by_id = {row["id"]: row for row in stale_rows}
        failures = []
        for mid in reserved:
            if mid not in rows_by_id:
                row = self.get_match(mid)
                if row:
                    rows_by_id[mid] = row
                else:
                    failures.append((mid, "match row missing for reserved charge"))
        # Include brackets interrupted before their first fight could create
        # a charge row, as well as brackets found through match_charges.
        tournament_ids = {row["id"] for row in active_tournaments}
        for mid, row in rows_by_id.items():
            try:
                charge = reserved.get(mid)
                stale = row.get("status") in ("queued", "running")
                if charge:
                    if row.get("status") == "queued":
                        self.settle_match_charge(mid, 0)
                    else:
                        finalize_match(self, mid, row, None, None)
                if stale:
                    self._rest("PATCH", "matches", params={"id": f"eq.{mid}"},
                               body={"status": "error", "error": error_msg})
            except Exception as exc:
                failures.append((mid, exc))
                print(f"[storage] cleanup billing failed for {mid}: {exc}")
        for tid in tournament_ids:
            try:
                self.abort_tournament_billing(tid)
                self.set_tournament_status(tid, "error", error_msg)
            except Exception as exc:
                failures.append((tid, exc))
                print(f"[storage] tournament cleanup failed for {tid}: {exc}")
        if failures:
            raise RuntimeError(
                f"cleanup could not settle {len(failures)} stale billing row(s)")

    def finish_match(self, mid, winner_side, method, turns, replay,
                     commentary=None, provenance=None):
        data = json.dumps(replay, separators=(",", ":")).encode()
        r = self.http.post(
            f"{self.url}/storage/v1/object/{BUCKET}/{mid}.json",
            content=data,
            headers={"Content-Type": "application/json",
                     "x-upsert": "true"})
        r.raise_for_status()
        body = {"status": "done", "winner_side": winner_side,
                "method": method, "turns": turns}
        if commentary:
            body["commentary"] = commentary
        # Tier S #3: proxy metrics from replay.meta.metrics -> match columns.
        # Omit absent historical metrics; missing schema is an error,
        # never a reason to discard current metrics silently.
        metrics = (replay.get("meta") or {}).get("metrics") or {}
        metric_keys = [
            "damage_dealt_a", "damage_dealt_b",
            "hits_landed_a", "hits_landed_b",
            "hits_attempted_a", "hits_attempted_b",
            "fallback_turns_a", "fallback_turns_b",
            "avg_distance",
        ]
        for k in metric_keys:
            if k in metrics:
                body[k] = metrics[k]
        if provenance:
            # Fail closed rather than marking an unversioned/downgraded
            # result done. Replay upload alone is not a completed match.
            self.set_provenance(mid, provenance)
        rows = self._rest(
            "PATCH", "matches",
            params={
                "id": f"eq.{mid}",
                "or": "(cancelled.eq.false,cancelled.is.null)",
            },
            body=body,
            prefer="return=representation",
        )
        return bool(rows)

    def get_match(self, mid):
        rows = self._rest("GET", "matches", params={"id": f"eq.{mid}"})
        if not rows:
            return None
        m = dict(rows[0])
        m["blind"] = 1 if m.get("blind") else 0
        m["voted"] = 1 if m.get("voted") else 0
        return m

    def get_replay(self, mid):
        r = self.http.get(f"{self.url}/storage/v1/object/{BUCKET}/{mid}.json")
        if r.status_code != 200:
            return None
        return r.json()

    def recent_matches(self, limit=20):
        rows = self._rest("GET", "matches", params={
            "status": "eq.done", "order": "created.desc", "limit": str(limit)})
        out = []
        for r in rows:
            m = dict(r)
            m["blind"] = 1 if m.get("blind") else 0
            m["voted"] = 1 if m.get("voted") else 0
            out.append(m)
        return out

    def export_matches(self, since=None, until=None, limit=10000,
                       include_votes=True, public_only=False):
        """Tier-A #3: mirror of SQLite export_matches for Supabase.
        See storage.py:LocalStorage.export_matches for definitions +
        rationale. `created` is a float epoch on the Supabase side too
        (create_match writes time.time()), so bounds pass as numeric."""
        params = {"status": "eq.done", "order": "created.asc,id.asc",
                  "limit": str(int(limit))}
        if public_only:
            params["or"] = "(blind.eq.false,voted.eq.true)"
        if since is not None:
            params["created"] = f"gte.{float(since)}"
            # PostgREST accepts multiple filters on the same column via
            # separate params only if the API surface uses `and=(...)` —
            # simpler: only ONE side-bound at a time via the direct
            # param, upper bound via the `and` block if both given.
        # If both bounds given, use the `and` composite (PostgREST doc'd
        # combinator). Documented here because it's non-obvious.
        if since is not None and until is not None:
            params.pop("created", None)
            params["and"] = f"(created.gte.{float(since)},created.lte.{float(until)})"
        elif until is not None:
            params["created"] = f"lte.{float(until)}"
        rows = self._paged("matches", params, limit=int(limit))
        rows = [dict(r) for r in rows]
        if include_votes and rows:
            mids = [r["id"] for r in rows]
            vrows = self._votes_for_matches(mids)
            by_mid = {}
            for v in vrows:
                by_mid.setdefault(v["match_id"], []).append(dict(v))
            for r in rows:
                r["votes"] = by_mid.get(r["id"], [])
        return rows

    def metrics_snapshot(self):
        return self._rest("POST", "rpc/arena_metrics_snapshot", body={})

    def vote_rate_stats(self, window_days=7):
        """Mirror of SQLite vote_rate_stats. The Supabase `matches.created`
        column is a float epoch (per create_match: `time.time()`), not
        an ISO timestamp, so we pass the threshold as a numeric compare
        (`gte.<epoch>`). Bounded to 10k rows per query — well above any
        realistic 7-day window even under HN-frontpage load."""
        import time as _time
        since_epoch = _time.time() - window_days * 86400

        def _count(params):
            r = self.http.request(
                "GET", f"{self.url}/rest/v1/matches",
                params={**params, "select": "id", "limit": "1"},
                headers={"Prefer": "count=exact"},
            )
            r.raise_for_status()
            cr = r.headers.get("content-range") or r.headers.get("Content-Range") or ""
            if "/" in cr:
                total = cr.rsplit("/", 1)[-1].strip()
                if total.isdigit():
                    return int(total)
            raise RuntimeError(f"missing Content-Range count header: {cr!r}")

        done_win  = _count({"status": "eq.done",
                            "created": f"gte.{since_epoch}"})
        voted_win = _count({"status": "eq.done", "voted": "eq.true",
                            "created": f"gte.{since_epoch}"})
        done_all  = _count({"status": "eq.done"})
        voted_all = _count({"status": "eq.done", "voted": "eq.true"})
        return {
            "window_days": window_days,
            "window": {"done": done_win, "voted": voted_win,
                       "rate": round(voted_win / done_win, 4) if done_win else 0.0},
            "lifetime": {"done": done_all, "voted": voted_all,
                         "rate": round(voted_all / done_all, 4) if done_all else 0.0},
        }

    def head_to_head(self, a, b, limit=50):
        """Order-insensitive H2H aggregate for the wait-screen card.
        Matches signature of LocalStorage.head_to_head — see that docstring."""
        if not a or not b:
            return {"total": 0, "a_wins": 0, "b_wins": 0, "draws": 0,
                    "avg_turns": 0, "recent": []}
        # PostgREST OR filter with safely double-quoted values so arbitrary
        # strings cannot inject filter grammar operators.
        qa, qb = _postgrest_quote(a), _postgrest_quote(b)
        or_clause = (f"and(model_a.eq.{qa},model_b.eq.{qb}),"
                     f"and(model_a.eq.{qb},model_b.eq.{qa})")
        rows = self._rest("GET", "matches", params={
            "status": "eq.done", "or": f"({or_clause})",
            "order":  "created.desc", "limit": str(limit)})
        rows = [dict(r) for r in (rows or [])]
        aw = bw = dr = 0
        turns_total = 0
        for r in rows:
            turns_total += (r.get("turns") or 0)
            side = r.get("winner_side")
            if side == "draw":
                dr += 1
                continue
            flip = bool(r.get("flip"))
            model_axis = ("a" if side == "a" else "b")
            if flip:
                model_axis = "b" if model_axis == "a" else "a"
            winner_model = r["model_a"] if model_axis == "a" else r["model_b"]
            if winner_model == a:
                aw += 1
            elif winner_model == b:
                bw += 1
        n = len(rows)
        return {
            "total":     n,
            "a_wins":    aw,
            "b_wins":    bw,
            "draws":     dr,
            "avg_turns": round(turns_total / n, 1) if n else 0,
            "recent":    [{"id": r["id"], "sharp": r["sharp"],
                            "weapon": r["weapon"], "turns": r["turns"]}
                           for r in rows[:8]],
        }

    # ------------------------------------------------------------ votes/elo
    def record_vote(self, mid, choice, axes=None, confidence=None, voter_tier="casual"):
        """One PostgREST request = one PostgreSQL transaction.

        No non-atomic fallback. Missing migrations, network errors and
        uniqueness violations must surface, never become a second Elo update.
        Retrying an ambiguous network result is safe: the RPC claims the match.
        """
        from voting import vote_fields
        fields = vote_fields(choice, axes, confidence, voter_tier)
        result = self._rest("POST", "rpc/record_match_vote", body={
            "p_match_id": mid, "p_choice": choice, **{'p_'+k:v for k,v in fields.items()}})
        if not result or not result.get('accepted'):
            return None
        result.pop('accepted', None)
        return {**result, **self.reveal(mid)}

    def reveal(self, mid):
        m = self.get_match(mid)
        flip = bool(m.get("flip"))
        canvas_a = m["model_b"] if flip else m["model_a"]
        canvas_b = m["model_a"] if flip else m["model_b"]
        return {
            "model_a": m["model_a"], "model_b": m["model_b"],
            "canvas_a_model": canvas_a, "canvas_b_model": canvas_b,
            "engine_winner_side": m["winner_side"], "method": m["method"],
            "flip": flip, "weapon": m.get("weapon") or "sword",
            "commentary": m.get("commentary") or "",
        }

    def objective_leaderboard(self, sharp=None, weapon=None, mode=None,
                              arena=None, blindfolded=None, spec_fingerprint=None, public_only=False):
        """Same engine outcomes/population as model_stats; sorted by damage."""
        rows = self.model_stats(sharp, weapon, mode, arena, blindfolded,
                                spec_fingerprint, public_only)
        return sorted(rows, key=lambda r: -(r["damage_per_turn"] or 0))

    def model_stats(self, sharp=None, weapon=None, mode=None, arena=None,
                    blindfolded=None, spec_fingerprint=None, public_only=False):
        """Descriptive metrics over exactly the metric-bearing quality population."""
        from model_metrics import aggregate_metrics
        rows = self.quality_rows(sharp, weapon, mode, arena, blindfolded,
                                 spec_fingerprint=spec_fingerprint,
                                 public_only=public_only, metrics_only=True)
        votes = self._votes_for_matches([r["id"] for r in rows])
        return aggregate_metrics(rows, {v["match_id"]: v["choice"] for v in votes})

    def preference_pairs(self, sharp=None, weapon=None, mode=None, arena=None,
                         blindfolded=None, tier=None, spec_fingerprint=None, public_only=False):
        """Mirror of SQLite preference_pairs: voted matches as raw
        (model_a, model_b, flip, choice) rows for the Bradley-Terry fit.

        PostgREST has no JOIN, so matches and votes are fetched separately
        and stitched in Python with the same rules as the SQLite side:
        most recent vote per match wins (GROUP BY ... HAVING MAX(created)),
        a match with no timed vote is dropped, and rows come back ordered
        by match creation time. ranking_eligible rides along as a real
        boolean (None reads as eligible, mirroring COALESCE(...,1)); the
        downstream fit skips ineligible rows.

        Tier labels are persisted by record_match_vote and filtered here.
        """
        mparams = {
            "status": "eq.done",
            "voted": "eq.true",
            "select": ("id,model_a,model_b,flip,ranking_eligible,created,"
                       "match_length,fallback_used"),
            "order": "created.asc,id.asc",
            "limit": "10000",
        }
        from benchmark import SPEC_FINGERPRINT
        mparams["spec_fingerprint"] = "eq." + (spec_fingerprint or SPEC_FINGERPRINT)
        if public_only:
            mparams["or"] = "(blind.eq.false,voted.eq.true)"
        if sharp:  mparams["sharp"]  = f"eq.{sharp}"
        if weapon: mparams["weapon"] = f"eq.{weapon}"
        if mode:   mparams["mode"]   = f"eq.{mode}"
        if arena:  mparams["arena"]  = f"eq.{arena}"
        if blindfolded is not None:
            mparams["blindfolded"] = f"eq.{'true' if blindfolded else 'false'}"
        matches = self._paged("matches", params=mparams)
        if not matches:
            return []
        mids = [m["id"] for m in matches]
        want_tier = tier in ("casual", "expert")
        try:
            votes = self._votes_for_matches(mids)
        except Exception:
            raise RuntimeError("votes query failed; apply supabase_schema.sql")
        # Most recent vote per match (first row wins created-ties —
        # deterministic where the SQL GROUP BY is arbitrary). Matches with
        # no timed vote are dropped, mirroring HAVING MAX(created).
        by_mid = {}
        for v in votes:
            by_mid.setdefault(v["match_id"], []).append(v)
        best = {}
        for mid, vs in by_mid.items():
            timed = [v for v in vs if v.get("created") is not None]
            if not timed:
                continue
            best[mid] = max(timed, key=lambda v: v["created"])
        by_id = {m["id"]: m for m in matches}
        out = []
        for mid, v in best.items():
            m = by_id.get(mid)
            if m is None:
                continue
            if want_tier and (v.get("voter_tier") or "casual") != tier:
                continue
            elig = m.get("ranking_eligible")
            out.append({
                "model_a": m["model_a"], "model_b": m["model_b"],
                "flip": bool(m.get("flip")),
                "choice": v.get("choice"),
                "ranking_eligible": (True if elig is None else bool(elig)) and not m.get("fallback_used"),
                "created": m.get("created"),
                "match_length": m.get("match_length"),
            })
        # NULLS-first to match SQLite's ORDER BY created ASC.
        out.sort(key=lambda r: (r["created"] is not None, r["created"] or 0))
        return out

    def quality_rows(self, sharp=None, weapon=None, mode=None, arena=None,
                     blindfolded=None, limit=None, spec_fingerprint=None, public_only=False, metrics_only=False):
        """Finished rows in exactly the requested scope, paged to exhaustion.
        Missing migrations and page failures surface, never downgrade labels.
        """
        from storage import LocalStorage
        cols = [c.strip() for c in LocalStorage.QUALITY_COLUMNS.split(",")]
        params = {"status": "eq.done", "order": "created.asc,id.asc",
                  "limit": str(limit) if limit is not None else "500"}
        from benchmark import SPEC_FINGERPRINT
        params["spec_fingerprint"] = "eq." + (spec_fingerprint or SPEC_FINGERPRINT)
        if public_only:
            params["or"] = "(blind.eq.false,voted.eq.true)"
        if sharp:  params["sharp"]  = f"eq.{sharp}"
        if weapon: params["weapon"] = f"eq.{weapon}"
        if mode:   params["mode"]   = f"eq.{mode}"
        if arena:  params["arena"]  = f"eq.{arena}"
        if blindfolded is not None:
            params["blindfolded"] = f"eq.{'true' if blindfolded else 'false'}"
        if metrics_only:
            params["damage_dealt_a"] = "not.is.null"
        params.pop("limit", None)
        rows = self._paged("matches", {**params, "select": ",".join(cols)}, limit=limit)
        return [dict(r) for r in rows]

    def leaderboard(self, sharp=None, weapon=None, mode=None, arena=None,
                    blindfolded=None, spec_fingerprint=None, public_only=False, pooled=False):
        """Mirror of SQLite leaderboard. Any of (sharp, weapon, mode,
        arena, blindfolded) can be None to skip that dimension. When
        ALL five are None the result aggregates per-model across every
        cell. Tier-S #3: blindfolded is the 5th eval axis."""
        params = {"order": "rating.desc"}
        from benchmark import SPEC_FINGERPRINT
        params["spec_fingerprint"] = "eq." + (spec_fingerprint or SPEC_FINGERPRINT)
        # Note: the `elo` table only stores voted-match aggregates and has no
        # `blind` or `voted` columns; `public_only` is accepted for contract
        # parity with LocalStorage and StorageContract.
        if sharp:  params["sharp"]  = f"eq.{sharp}"
        if weapon: params["weapon"] = f"eq.{weapon}"
        if mode:   params["mode"]   = f"eq.{mode}"
        if arena:  params["arena"]  = f"eq.{arena}"
        if blindfolded is not None:
            params["blindfolded"] = f"eq.{'true' if blindfolded else 'false'}"
        if not pooled:
            rows = self._paged("elo", params={**params, "order": "rating.desc,model.asc,sharp.asc,weapon.asc,mode.asc,arena.asc,blindfolded.asc"})
            return [dict(r) for r in rows]
        # No filters => aggregate per-model across every cell.
        rows = self._paged("elo", params={**params, "order": "rating.desc,model.asc,sharp.asc,weapon.asc,mode.asc,arena.asc,blindfolded.asc"})
        agg = {}
        for r in rows:
            a = agg.setdefault(r["model"], {
                "model": r["model"], "spec_fingerprint": spec_fingerprint or SPEC_FINGERPRINT,
                "sharp": "ALL", "weapon": "ALL",
                "mode": "ALL", "arena": "ALL", "blindfolded": "mixed", "pooled": True,
                "rating": [], "wins": 0, "losses": 0, "draws": 0})
            a["rating"].append(r["rating"])
            a["wins"] += r["wins"]; a["losses"] += r["losses"]; a["draws"] += r["draws"]
        out = []
        for a in agg.values():
            a["rating"] = sum(a["rating"]) / len(a["rating"])
            out.append(a)
        out.sort(key=lambda x: -x["rating"])
        return out

    # ============================================================
    # Tournaments (mirrors LocalStorage; Postgres tables in Supabase)
    # ============================================================
    def create_tournament(self, name, models, weapon, sharp, arena, mode,
                          billing=None, return_info=False):
        tid = uuid.uuid4().hex[:12]
        if billing is not None and not (billing.get("quote") or {}).get("platform_paid"):
            # Free/scripted brackets use the ordinary anonymous table insert;
            # tournament_billing is exclusively for verified paid accounts.
            billing = None
        body = {
            "id": tid, "created": time.time(), "name": name,
            "size": len(models), "weapon": weapon,
            "sharp": ",".join(sharp), "arena": arena, "mode": mode,
            "status": "queued", "current_round": 0,
            "models": json.dumps(models),
        }
        if billing is not None:
            result = self._billing_rpc("create_tournament_with_billing", {
                "p_tournament": body, "p_billing": billing,
            })
            if return_info:
                return result
            return result["tournament_id"]
        self._rest("POST", "tournaments", body=body)
        if return_info:
            return {"tournament_id": tid, "created": True}
        return tid

    def get_tournament_billing(self, tid):
        rows = self._rest("GET", "tournament_billing", params={
            "tournament_id": f"eq.{tid}", "limit": "1",
        })
        if not rows:
            return None
        out = dict(rows[0])
        if isinstance(out.get("quote"), str):
            try:
                out["quote"] = json.loads(out["quote"])
            except (TypeError, ValueError):
                out["quote"] = {}
        return out

    def abort_tournament_billing(self, tid):
        return self._billing_rpc("abort_tournament_billing", {
            "p_tournament_id": tid,
        })

    def set_tournament_status(self, tid, status, error=None):
        self._rest("PATCH", "tournaments", params={"id": f"eq.{tid}"},
                   body={"status": status, "error": error})

    def set_tournament_round(self, tid, round_n):
        self._rest("PATCH", "tournaments", params={"id": f"eq.{tid}"},
                   body={"current_round": round_n})

    def finish_tournament(self, tid, winner_model):
        self._rest("PATCH", "tournaments", params={"id": f"eq.{tid}"},
                   body={"status": "done", "winner_model": winner_model})

    def get_tournament(self, tid):
        rows = self._rest("GET", "tournaments", params={"id": f"eq.{tid}"})
        if not rows:
            return None
        t = dict(rows[0])
        try:
            t["models"] = json.loads(t["models"]) if t.get("models") else []
        except Exception:
            t["models"] = []
        ms = self._rest("GET", "tournament_matches", params={
            "tournament_id": f"eq.{tid}",
            "order": "round.asc,slot.asc"})
        t["matches"] = [dict(m) for m in (ms or [])]
        return t

    def recent_tournaments(self, limit=20):
        rows = self._rest("GET", "tournaments", params={
            "order": "created.desc", "limit": str(limit)})
        return [dict(r) for r in (rows or [])]

    def add_tournament_match(self, tid, round_n, slot, model_a, model_b):
        self._rest("POST", "tournament_matches", body={
            "tournament_id": tid, "round": round_n, "slot": slot,
            "model_a": model_a, "model_b": model_b})

    def bind_tournament_match(self, tid, round_n, slot, match_id):
        self._rest("PATCH", "tournament_matches",
                   params={"tournament_id": f"eq.{tid}",
                           "round": f"eq.{round_n}",
                           "slot":  f"eq.{slot}"},
                   body={"match_id": match_id})

    def set_tournament_match_winner(self, tid, round_n, slot, winner_model):
        self._rest("PATCH", "tournament_matches",
                   params={"tournament_id": f"eq.{tid}",
                           "round": f"eq.{round_n}",
                           "slot":  f"eq.{slot}"},
                   body={"winner_model": winner_model})
