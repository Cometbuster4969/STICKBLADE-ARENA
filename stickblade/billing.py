"""Authentication, credit admission and Stripe billing boundary.

This module contains no production credentials and performs no network calls
at import time.  Supabase verifies user access tokens; Stripe verifies webhook
signatures.  The storage adapters own the atomic database changes.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from typing import Any

import httpx

from model_access import ModelAccessError, quote_for_models, quote_tournament


class BillingError(Exception):
    """An HTTP-safe billing/authentication failure."""

    def __init__(self, message: str, status_code: int = 400,
                 code: str = "billing_error"):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class AuthenticationRequired(BillingError):
    def __init__(self, message: str = "Google sign-in is required for paid models"):
        super().__init__(message, 401, "authentication_required")


class InsufficientCredits(BillingError):
    def __init__(self, message: str = "insufficient credits"):
        super().__init__(message, 402, "insufficient_credits")


class PaymentConfigurationError(BillingError):
    def __init__(self, message: str = "billing is not configured"):
        super().__init__(message, 503, "billing_configuration_error")


_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._~+-]{1,128}$")


def bearer_token(request) -> str | None:
    """Extract a bearer token without ever logging or persisting it."""
    value = request.headers.get("authorization", "") if request is not None else ""
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    token = token.strip()
    if len(token) > 8192:
        raise AuthenticationRequired("invalid authorization token")
    return token


def idempotency_key(request) -> str:
    """Return a validated idempotency key, generating one for new clients."""
    value = request.headers.get("idempotency-key", "").strip() if request is not None else ""
    if not value:
        return secrets.token_urlsafe(24)
    if not _IDEMPOTENCY_RE.fullmatch(value):
        raise BillingError("invalid Idempotency-Key header", 400,
                           "invalid_idempotency_key")
    return value


def _supabase_auth_config() -> tuple[str, str]:
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    # The anon key is preferred for Auth.  The existing service-role key may
    # be used only server-side as a fallback for older deployments; it is
    # never sent to the browser or included in an error response.
    key = (os.environ.get("SUPABASE_ANON_KEY", "").strip()
           or os.environ.get("SUPABASE_KEY", "").strip())
    if not url or not key:
        raise PaymentConfigurationError(
            "Supabase authentication is not configured")
    return url, key


def _google_identity(data: dict) -> bool:
    app = data.get("app_metadata") or {}
    providers = app.get("providers") or []
    if app.get("provider") == "google" or "google" in providers:
        return True
    return any((identity or {}).get("provider") == "google"
               for identity in (data.get("identities") or []))


def _email_verified(data: dict) -> bool:
    # user_metadata is writable by the user and must never be treated as
    # proof of verification.  Supabase's confirmed timestamps (or its
    # top-level verified flag) are the trusted identity-service signals.
    return bool(data.get("email_confirmed_at") or data.get("confirmed_at")
                or data.get("email_verified") is True)


def verify_google_user(token: str) -> dict:
    """Verify a Supabase access token and require a verified Google identity."""
    if not token:
        raise AuthenticationRequired()
    url, key = _supabase_auth_config()
    try:
        response = httpx.get(
            f"{url}/auth/v1/user",
            headers={"apikey": key, "Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
    except httpx.HTTPError as exc:
        raise BillingError("identity service unavailable", 503,
                           "identity_service_unavailable") from exc
    if response.status_code != 200:
        raise AuthenticationRequired("invalid or expired sign-in session")
    try:
        data = response.json()
    except ValueError as exc:
        raise BillingError("invalid identity response", 502,
                           "identity_service_error") from exc
    user_id = data.get("id")
    email = data.get("email")
    if not user_id or not email or not _google_identity(data) \
            or not _email_verified(data):
        raise AuthenticationRequired(
            "a verified Google account is required for paid models")
    return {"id": str(user_id), "email": str(email), "email_verified": True}


def authorize_match(request, model_a: str, model_b: str,
                    byok: bool = False) -> dict:
    """Quote a match and verify identity only when platform credits are due."""
    quote = quote_for_models(model_a, model_b, byok=byok)
    if not quote["platform_paid"]:
        return {**quote, "user": None}
    token = bearer_token(request)
    if not token:
        raise AuthenticationRequired()
    return {**quote, "user": verify_google_user(token)}


def authorize_tournament(request, models: list[str], byok: bool = False) -> dict:
    """Authorize a bracket and return its conservative credit preflight.

    Free and scripted brackets deliberately stay anonymous.  If any selected
    fighter requires platform credits, the same verified-Google identity rule
    as a single paid match applies; there is no anonymous paid-bracket path.
    """
    quote = quote_tournament(models, byok=byok)
    if not quote["platform_paid"]:
        return {**quote, "user": None}
    token = bearer_token(request)
    if not token:
        raise AuthenticationRequired("Google sign-in is required for paid tournaments")
    return {**quote, "user": verify_google_user(token)}


def match_request_hash(req, seed: int | None, byok: bool = False) -> str:
    """Hash semantic match input for idempotent paid-match retries.

    Random seed/flip values are excluded when the client did not pin them;
    otherwise a retry would look like a different request merely because the
    server drew a new random value.  BYOK is included without the API key:
    switching between direct payment and platform credits must not reuse an
    existing reservation under a different payment route.
    """
    payload = {
        "model_a": req.model_a,
        "model_b": req.model_b,
        "sharp": list(req.sharp),
        "blind": req.blind,
        "mode": req.mode,
        "weapon": req.weapon,
        "arena": req.arena,
        "blindfolded": req.blindfolded,
        "match_length": req.match_length,
        "fallback_policy": req.fallback_policy,
        "byok": bool(byok),
    }
    if req.seed is not None:
        payload["seed"] = req.seed
    if req.flip is not None:
        payload["flip"] = req.flip
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def storage_billing_context(quote: dict, user: dict | None, req,
                            seed: int | None, key: str) -> dict:
    """Build the private billing payload passed to the storage adapter."""
    if (not quote["platform_paid"] or not user
            or user.get("email_verified") is not True):
        raise BillingError("paid match requires a verified Google identity", 401,
                           "authentication_required")
    costs = {slot["slot"]: slot["credits"] for slot in quote["paid_slots"]}
    return {
        "user_id": user["id"],
        "email": user["email"],
        "email_verified": True,
        "cost_a": costs.get("a", 0),
        "cost_b": costs.get("b", 0),
        "reserved_cost": quote["total_credits"],
        "model_a": req.model_a,
        "model_b": req.model_b,
        "request_hash": match_request_hash(
            req, seed, byok=bool(quote.get("byok"))),
        "idempotency_key": key,
        "allowed_paid_models": list(quote.get("allowed_paid_models") or []),
        "byok": bool(quote.get("byok")),
    }


def tournament_match_billing(quote: dict, user: dict, model_a: str,
                             model_b: str, tournament_id: str,
                             match_id: str, round_n: int, slot: int) -> dict:
    """Build the exact two-slot reservation for one bracket fight.

    The tournament-level quote is only an admission/preflight bound.  This
    context is deliberately derived again from the actual pair so a later
    round cannot reserve a stale or attacker-supplied price.
    """
    if (not user or user.get("email_verified") is not True
            or not quote.get("platform_paid")):
        raise BillingError("paid tournament requires a verified Google identity", 401,
                           "authentication_required")
    fight = quote_for_models(model_a, model_b, byok=False)
    if not fight["platform_paid"]:
        raise BillingError("tournament fight has no paid reservation", 400,
                           "invalid_credit_quote")
    # The bracket's original paid roster is authoritative.  A later-round
    # winner is always one of those models; never accept a new paid ID from
    # worker state without checking it against the admission quote.
    allowed = set(quote.get("allowed_paid_models") or [])
    for model_id in (model_a, model_b):
        if model_access_paid(model_id) and model_id not in allowed:
            raise BillingError("paid tournament roster changed", 409,
                               "tournament_roster_conflict")
    request_hash = hashlib.sha256(json.dumps({
        "tournament_id": tournament_id, "round": round_n, "slot": slot,
        "model_a": model_a, "model_b": model_b,
        "cost_a": next((x["credits"] for x in fight["paid_slots"]
                        if x["slot"] == "a"), 0),
        "cost_b": next((x["credits"] for x in fight["paid_slots"]
                        if x["slot"] == "b"), 0),
    }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    costs = {x["slot"]: x["credits"] for x in fight["paid_slots"]}
    return {
        "user_id": user["id"], "email": user["email"],
        "email_verified": True,
        "cost_a": costs.get("a", 0), "cost_b": costs.get("b", 0),
        "reserved_cost": fight["total_credits"],
        "model_a": model_a, "model_b": model_b,
        "request_hash": request_hash,
        # The bracket position, not a fresh random match id, is the retry
        # identity.  A worker retry must return the original fight/hold rather
        # than reserve a second copy of the same round and slot.
        "idempotency_key": f"tournament:{tournament_id}:{round_n}:{slot}",
        "allowed_paid_models": fight["allowed_paid_models"],
        "byok": False, "tournament_id": tournament_id,
        "tournament_round": round_n, "tournament_slot": slot,
    }


def tournament_storage_context(quote: dict, user: dict | None, req,
                               key: str) -> dict:
    """Persist only the verified identity and server-derived bracket quote."""
    if (quote.get("platform_paid") and (not user
            or user.get("email_verified") is not True)):
        raise BillingError("paid tournament requires a verified Google identity", 401,
                           "authentication_required")
    payload = {
        "name": req.name, "models": list(req.models), "weapon": req.weapon,
        "sharp": list(req.sharp), "arena": req.arena, "mode": req.mode,
    }
    request_hash = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "user_id": user["id"] if user else None,
        "email": user["email"] if user else None,
        "email_verified": True if user else False,
        "quote": quote,
        "request_hash": request_hash,
        "idempotency_key": key,
    }


def model_access_paid(model_id: str) -> bool:
    # Local import avoids making the policy module depend on billing and also
    # keeps this helper useful to callers that only need a tier check.
    from model_access import access_for
    return access_for(model_id).get("tier") == "paid"


def fighter_billing_contexts(base: dict | None, match_id: str,
                             model_a: str, model_b: str,
                             flip: bool) -> dict:
    """Attach per-fighter, per-run authorization to a Match.

    The tracker is deliberately in-memory only.  It records whether the
    selected platform-paid model actually received a provider call (including
    a failed/timed-out attempt), which is what settlement refunds are based
    on.  No API key, email, or other secret is placed in this object.
    """
    base = dict(base or {})
    request_byok = bool(base.get("byok"))
    platform_paid = bool(base.get("platform_paid"))
    contexts = {}
    # fighter 1/2 are canvas sides after the flip; slot a/b remain the
    # original request order used by match_charges.
    for fid, slot, selected in (
        (1, "b" if flip else "a", model_b if flip else model_a),
        (2, "a" if flip else "b", model_a if flip else model_b),
    ):
        from model_access import access_for, byok_eligible
        selected_tier = access_for(selected).get("tier")
        slot_byok = bool(request_byok and byok_eligible(selected))
        slot_paid = bool(platform_paid and not slot_byok
                         and selected_tier == "paid")
        contexts[fid] = {
            **base,
            "match_id": match_id,
            "slot": slot,
            "selected_model": selected,
            "selected_tier": selected_tier,
            "slot_paid": slot_paid,
            # Per-slot, not request-wide: a Groq slot in a mixed BYOK match
            # still uses server credentials and must be settled.
            "byok": slot_byok,
            "tracker": {"calls": 0, "models": {}, "lock": threading.Lock()},
        }
    return {"fighters": contexts}


def _credit_packs() -> list[dict]:
    raw = os.environ.get("STRIPE_CREDIT_PACKS_JSON", "").strip()
    if not raw:
        raise PaymentConfigurationError("Stripe credit packs are not configured")
    try:
        packs = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise PaymentConfigurationError("invalid Stripe credit pack configuration") from exc
    if not isinstance(packs, list) or not packs:
        raise PaymentConfigurationError("Stripe credit packs are not configured")
    seen = set()
    seen_prices = set()
    for pack in packs:
        if not isinstance(pack, dict):
            raise PaymentConfigurationError("invalid Stripe credit pack")
        pack_id = pack.get("id")
        price_id = pack.get("price_id")
        credits = pack.get("credits")
        amount = pack.get("amount_minor")
        currency = pack.get("currency", "usd")
        if (not isinstance(pack_id, str) or not pack_id.strip()
                or pack_id in seen or not isinstance(price_id, str)
                or not price_id.strip() or price_id in seen_prices):
            raise PaymentConfigurationError("invalid Stripe credit pack")
        if isinstance(credits, bool) or not isinstance(credits, int) or credits <= 0:
            raise PaymentConfigurationError("invalid credit pack amount")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise PaymentConfigurationError("invalid credit pack price")
        if not isinstance(currency, str) or not re.fullmatch(r"[a-z]{3}", currency.lower()):
            raise PaymentConfigurationError("invalid credit pack currency")
        seen.add(pack_id)
        seen_prices.add(price_id)
    return packs


def credit_packs_public() -> list[dict]:
    """Return pack details safe for the account page (never price IDs)."""
    return [{
        "id": p["id"],
        "name": p.get("name") or p["id"],
        "credits": p["credits"],
        "amount_minor": p["amount_minor"],
        "currency": p.get("currency", "usd").lower(),
    } for p in _credit_packs()]


def _stripe():
    if not os.environ.get("STRIPE_SECRET_KEY", "").strip():
        raise PaymentConfigurationError("Stripe is not configured")
    import stripe
    stripe.api_key = os.environ["STRIPE_SECRET_KEY"].strip()
    return stripe


def create_checkout_session(user: dict, pack_id: str) -> dict:
    """Create a Stripe Checkout session using server-side pack configuration."""
    packs = {p["id"]: p for p in _credit_packs()}
    pack = packs.get(pack_id)
    if not pack:
        raise BillingError("unknown credit pack", 404, "unknown_credit_pack")
    stripe = _stripe()
    site = os.environ.get("PUBLIC_SITE_URL", "https://stickblade-arena.vercel.app").rstrip("/")
    try:
        session = stripe.checkout.Session.create(
            mode="payment",
            client_reference_id=user["id"],
            line_items=[{"price": pack["price_id"], "quantity": 1}],
            metadata={"pack_id": pack["id"], "user_id": user["id"]},
            success_url=os.environ.get(
                "STRIPE_SUCCESS_URL", f"{site}/account?checkout=success"),
            cancel_url=os.environ.get(
                "STRIPE_CANCEL_URL", f"{site}/account?checkout=cancelled"),
        )
    except Exception as exc:
        # Do not return provider response bodies: they can contain request
        # details or other sensitive information.
        raise BillingError("could not create checkout session", 502,
                           "checkout_unavailable") from exc
    if not getattr(session, "url", None):
        raise BillingError("checkout session has no URL", 502,
                           "checkout_unavailable")
    return {"url": session.url, "session_id": session.id}


def handle_stripe_webhook(store, payload: bytes, signature: str | None) -> dict:
    """Verify and process a Stripe event exactly once.

    The amount, currency and pack are checked against server configuration
    before any credits are granted.  Storage performs the final idempotency
    check in the same transaction as the balance update.
    """
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret or not signature:
        raise PaymentConfigurationError("Stripe webhooks are not configured")
    stripe = _stripe()
    try:
        event = stripe.Webhook.construct_event(payload, signature, secret)
    except Exception as exc:
        raise BillingError("invalid Stripe webhook signature", 400,
                           "invalid_webhook_signature") from exc
    event_type = event.get("type")
    if event_type not in ("checkout.session.completed",
                          "checkout.session.async_payment_succeeded"):
        return {"received": True, "ignored": True}
    session = (event.get("data") or {}).get("object") or {}
    if session.get("payment_status") != "paid" or session.get("mode") != "payment":
        return {"received": True, "ignored": True}
    metadata = session.get("metadata") or {}
    client_user = session.get("client_reference_id")
    metadata_user = metadata.get("user_id")
    # Both values are written by our Checkout endpoint.  Requiring them to
    # agree prevents a signed event with ambiguous ownership from granting
    # credits to a different account.
    if (not client_user or not metadata_user
            or str(client_user) != str(metadata_user)):
        raise BillingError("checkout session has inconsistent billing metadata",
                           400, "invalid_checkout_session")
    user_id = str(client_user)
    pack_id = metadata.get("pack_id")
    event_id = event.get("id")
    session_id = session.get("id")
    if not pack_id or not event_id or not session_id:
        raise BillingError("checkout session is missing billing metadata", 400,
                           "invalid_checkout_session")
    packs = {p["id"]: p for p in _credit_packs()}
    pack = packs.get(pack_id)
    if not pack:
        raise BillingError("unknown credit pack", 400, "unknown_credit_pack")
    if session.get("amount_total") != pack["amount_minor"] \
            or str(session.get("currency", "")).lower() != pack.get("currency", "usd").lower():
        raise BillingError("checkout amount does not match credit pack", 400,
                           "checkout_amount_mismatch")
    result = store.record_credit_purchase(
        user_id=str(user_id),
        event_id=str(event_id),
        checkout_session_id=str(session_id),
        pack_id=pack_id,
        amount_minor=int(pack["amount_minor"]),
        currency=pack.get("currency", "usd").lower(),
        credits=int(pack["credits"]),
    )
    return {"received": True, **result}


def wait_for_match_provider_calls(match, timeout_s: float = 2.0) -> set[str]:
    """Return paid slots with provider threads still running.

    Timeout-based fallback can return while an earlier request is still in
    flight.  Settlement must not refund that slot before the request has had
    a chance to record its call.  A bounded wait plus charging an unresolved
    paid slot is safer than allowing a late, unbilled provider request.
    """
    import time

    trackers = []
    for brain in (getattr(match, "b1", None), getattr(match, "b2", None)):
        context = getattr(brain, "_billing", None) or {}
        if not context.get("slot_paid"):
            continue
        tracker = context.get("tracker") or {}
        if tracker.get("threads") or tracker.get("billable_threads"):
            trackers.append((context.get("slot"), tracker))
    if not trackers:
        return set()
    deadline = time.monotonic() + max(0.0, timeout_s)
    unresolved = set()
    while True:
        unresolved = set()
        for slot, tracker in trackers:
            lock = tracker.get("lock")
            if lock is not None:
                with lock:
                    threads = list(tracker.get(
                        "billable_threads", tracker.get("threads") or ()) or ())
            else:
                threads = list(tracker.get(
                    "billable_threads", tracker.get("threads") or ()) or ())
            if any(thread.is_alive() for thread in threads):
                unresolved.add(slot)
        if not unresolved or time.monotonic() >= deadline:
            return unresolved
        time.sleep(0.01)


def finalize_match(store, mid: str, match_row: dict | None,
                   match, provenance: dict | None) -> dict | None:
    """Settle a reserved match charge from actual provider-call usage.

    A paid slot is charged when that fighter made at least one provider call;
    unused slots are refunded.  A crash with no usable usage record fails
    closed by consuming the reservation instead of creating free paid usage.
    """
    charge = store.get_match_charge(mid)
    if not charge:
        return None
    if charge.get("status") in ("settled", "partial", "refunded"):
        return store.settle_match_charge(
            mid, int(charge.get("charged_cost") or 0))

    unresolved = set()
    if match is not None:
        unresolved = wait_for_match_provider_calls(match)
        try:
            # Rebuild after draining so calls which finished during the wait
            # are included even if the worker built provenance earlier.
            provenance = match.build_provenance()
        except Exception:
            provenance = None
        if provenance is None:
            return store.settle_match_charge(
                mid, int(charge.get("reserved_cost") or 0))
    elif provenance is None and match_row:
        recorded = match_row.get("billing_usage_recorded")
        if isinstance(recorded, str):
            recorded = recorded.lower() in ("1", "true", "yes", "t")
        status = match_row.get("status")
        if recorded:
            provenance = {
                "paid_calls_a": match_row.get("paid_calls_a") or 0,
                "paid_calls_b": match_row.get("paid_calls_b") or 0,
                "api_calls_a": match_row.get("api_calls_a") or 0,
                "api_calls_b": match_row.get("api_calls_b") or 0,
            }
        elif status == "done":
            # Legacy completed rows predate paid-call counters.  Their API
            # counters are the only safe compatibility signal.
            provenance = {
                "api_calls_a": match_row.get("api_calls_a") or 0,
                "api_calls_b": match_row.get("api_calls_b") or 0,
            }
        elif status == "queued":
            provenance = {"paid_calls_a": 0, "paid_calls_b": 0}
        else:
            # A running/error row without a persistence marker may have made
            # calls before the process died.  Never turn that into a refund.
            return store.settle_match_charge(
                mid, int(charge.get("reserved_cost") or 0))

    flip = bool((match_row or {}).get("flip", False))
    charged = 0
    provenance = provenance or {}
    has_paid_usage = "paid_calls_a" in provenance or "paid_calls_b" in provenance
    for slot in ("a", "b"):
        cost = int(charge.get(f"cost_{slot}") or 0)
        if not cost:
            continue
        if slot in unresolved:
            charged += cost
            continue
        prov_side = slot
        if flip:
            prov_side = "b" if slot == "a" else "a"
        if has_paid_usage:
            calls = int(provenance.get(f"paid_calls_{prov_side}") or 0)
        else:
            # Compatibility for provenance produced before paid-call
            # tracking.  New workers always emit the explicit fields.
            calls = int(provenance.get(f"api_calls_{prov_side}") or 0)
        if calls > 0:
            charged += cost
    reserved = int(charge.get("reserved_cost") or 0)
    charged = max(0, min(charged, reserved))
    return store.settle_match_charge(mid, charged)
