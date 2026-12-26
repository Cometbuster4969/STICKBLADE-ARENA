"""Explicit model access and credit pricing.

The old API inferred ``paid`` from the absence of a ``:free`` suffix.  That
is not safe for a billing system: Groq has its own quota, OpenRouter's
auto-router does not follow the suffix convention, and a newly added model
must not accidentally become free.

This module is deliberately independent of the storage and HTTP layers.  It
provides a small, testable policy used by the roster, match admission and the
buddy-model fallback filter.

Production prices are environment configuration, not guessed defaults.  A
paid model without a positive integer credit cost is unavailable (fail
closed).  Tests and staging can provide prices through
``STICKBLADE_PAID_CREDIT_COSTS_JSON``; per-model overrides can be supplied
through ``STICKBLADE_MODEL_ACCESS_JSON``.
"""
from __future__ import annotations

import json
import os
from typing import Any


# Current roster entries whose provider-free status is intentional.  Keep
# this list explicit: adding a new model must not silently make it free.
FREE_MODEL_IDS = frozenset({
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nvidia/nemotron-3.5-lightning:free",
    # Special OpenRouter auto-router entry in the roster's free tier.
    "openrouter/free",
})

# Current non-suffixed roster models.  They are paid by default until an
# operator explicitly classifies one as free or supplies a credit price.
PAID_MODEL_IDS = frozenset({
    "openai/gpt-4o-mini",
    "groq:llama-3.3-70b-versatile",
    "groq:llama-3.1-8b-instant",
    "groq:openai/gpt-oss-120b",
    "groq:openai/gpt-oss-20b",
    "groq:deepseek-r1-distill-llama-70b",
    "groq:moonshotai/kimi-k2-instruct",
})


class ModelAccessError(Exception):
    """A model cannot be admitted under the current access configuration."""

    def __init__(self, message: str, status_code: int = 400,
                 code: str = "model_access_error"):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def _object_env(name: str) -> dict[str, Any]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ModelAccessError(
            f"{name} must contain a valid JSON object", 503,
            "billing_configuration_error") from exc
    if not isinstance(value, dict):
        raise ModelAccessError(
            f"{name} must contain a JSON object", 503,
            "billing_configuration_error")
    return value


def _positive_credits(value: Any) -> int | None:
    # bool is an int in Python, but is never a valid credit price.
    if isinstance(value, bool):
        return None
    try:
        credits = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if credits <= 0 or credits != value and isinstance(value, float):
        return None
    # Do not accept strings such as "1.5" or values with fractional parts.
    if isinstance(value, str) and not value.strip().isdigit():
        return None
    return credits


def _override(model_id: str) -> dict[str, Any] | None:
    overrides = _object_env("STICKBLADE_MODEL_ACCESS_JSON")
    value = overrides.get(model_id)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ModelAccessError(
            f"invalid access override for {model_id}", 503,
            "billing_configuration_error")
    tier = value.get("tier")
    if tier not in ("free", "paid", "no-api"):
        raise ModelAccessError(
            f"invalid access tier for {model_id}", 503,
            "billing_configuration_error")
    return value


def access_for(model_id: str) -> dict[str, Any]:
    """Return the explicit access record for one model ID.

    Unknown non-``:free`` custom IDs are paid by default.  The existing
    custom-model gate in ``security.py`` still decides whether they may be
    used at all; this function only describes their billing class.
    """
    if not model_id:
        return {"tier": "paid", "credit_cost": None, "available": False,
                "requires_auth": True}
    if model_id.startswith(("mock:", "bot:")):
        return {"tier": "no-api", "credit_cost": 0, "available": True,
                "requires_auth": False}

    override = _override(model_id)
    if override is not None:
        tier = override["tier"]
        if tier == "no-api":
            return {"tier": tier, "credit_cost": 0, "available": True,
                    "requires_auth": False}
        if tier == "free":
            return {"tier": tier, "credit_cost": 0, "available": True,
                    "requires_auth": False}
        if "credit_cost" in override:
            cost = _positive_credits(override.get("credit_cost"))
            if cost is None:
                # An explicit invalid/zero override is an operator error, not
                # permission to silently charge the global fallback price.
                raise ModelAccessError(
                    f"invalid credit price for {model_id}", 503,
                    "billing_configuration_error")
        else:
            cost = paid_credit_cost(model_id)
        return {"tier": tier, "credit_cost": cost,
                "available": cost is not None, "requires_auth": True}

    if model_id in FREE_MODEL_IDS or model_id.endswith(":free"):
        return {"tier": "free", "credit_cost": 0, "available": True,
                "requires_auth": False}
    # PAID_MODEL_IDS is intentionally not required here: any unknown paid
    # custom ID is also paid by default, and the admission layer rejects it
    # unless it is an explicitly permitted BYOK request.
    cost = paid_credit_cost(model_id)
    return {"tier": "paid", "credit_cost": cost,
            "available": cost is not None, "requires_auth": True}


def paid_credit_cost(model_id: str) -> int | None:
    """Read a paid model's per-fighter credit price, if configured."""
    costs = _object_env("STICKBLADE_PAID_CREDIT_COSTS_JSON")
    value = costs.get(model_id)
    if value is None:
        return None
    cost = _positive_credits(value)
    if cost is None:
        raise ModelAccessError(
            f"invalid credit price for {model_id}", 503,
            "billing_configuration_error")
    return cost


def byok_eligible(model_id: str) -> bool:
    """Whether a request-scoped OpenRouter key can pay for this model.

    BYOK is OpenRouter-only in the existing engine.  In particular, a Groq
    model must not silently switch to the server's Groq key merely because a
    user supplied an OpenRouter key.
    """
    return bool(model_id and "/" in model_id
                and not model_id.startswith("groq:"))


def quote_for_models(model_a: str, model_b: str, byok: bool = False) -> dict:
    """Return per-slot platform credit costs for a match.

    A BYOK-eligible paid model is paid by the user directly and therefore has
    no platform credit cost.  A paid Groq model never receives that exemption.
    """
    slots = []
    byok_slots = []
    total = 0
    for slot, model_id in (("a", model_a), ("b", model_b)):
        access = access_for(model_id)
        if access["tier"] != "paid":
            continue
        if byok and byok_eligible(model_id):
            byok_slots.append(slot)
            continue
        cost = access.get("credit_cost")
        if cost is None or not access.get("available", False):
            raise ModelAccessError(
                f"paid model pricing is not configured for {model_id}", 503,
                "paid_model_pricing_unavailable")
        slots.append({"slot": slot, "model_id": model_id, "credits": cost})
        total += cost
    return {
        "total_credits": total,
        "paid_slots": slots,
        "byok_slots": byok_slots,
        "byok": bool(byok),
        "platform_paid": total > 0,
        # Only slots actually paid by the platform are authorized for
        # server-paid fallback.  A BYOK key never authorizes a Groq/model
        # that still has to use the server's credentials.
        "allowed_paid_models": [slot["model_id"] for slot in slots],
    }


def quote_tournament(models: list[str], byok: bool = False) -> dict:
    """Quote the paid fighters in a bracket without inventing prices.

    A tournament has no reliable final pairings before it starts.  The
    admission quote therefore describes every selected paid fighter and the
    conservative upper bound used for the account preflight.  The worker
    reserves each actual fight's two slot prices atomically immediately
    before creating that fight's match row.
    """
    models = list(models or [])
    selected = []
    byok_slots = []
    for model_id in models:
        access = access_for(model_id)
        if access["tier"] != "paid":
            continue
        if byok and byok_eligible(model_id):
            byok_slots.append(model_id)
            continue
        cost = access.get("credit_cost")
        if cost is None or not access.get("available", False):
            raise ModelAccessError(
                f"paid model pricing is not configured for {model_id}", 503,
                "paid_model_pricing_unavailable")
        selected.append({"model_id": model_id, "credits": cost})
    # Each selected model can appear at most once per round.  This is an
    # upper bound, not a promise that every credit will be spent; unused
    # tournament reservations are refunded when the bracket finishes/errors.
    rounds = max(1, (len(models)).bit_length() - 1) if len(models) in (4, 8) else 1
    upper_bound = sum(item["credits"] for item in selected) * rounds
    return {
        "models": models,
        "paid_models": selected,
        "byok_models": byok_slots,
        "total_credits": upper_bound,
        "platform_paid": bool(selected),
        "byok": bool(byok),
        # selected already excludes models paid directly through BYOK;
        # Groq remains platform-paid and must stay in the allowlist.
        "allowed_paid_models": [x["model_id"] for x in selected],
    }


def public_model_meta(model_id: str) -> dict:
    """Billing metadata safe to include in the public roster response."""
    access = access_for(model_id)
    return {
        "access_tier": access["tier"],
        "credit_cost": access.get("credit_cost"),
        "requires_auth": bool(access.get("requires_auth")),
        "available": bool(access.get("available")),
    }
