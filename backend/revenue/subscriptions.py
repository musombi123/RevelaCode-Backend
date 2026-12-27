"""Subscription and entitlement services for the existing Jumuiya Revenue Engine.

Paid subscriptions are created only from a provider-adapter callback that is
HMAC-authenticated after that adapter independently verifies the payment with
the payment provider. This module never assumes that a browser return or an
unsigned provider callback means money was received.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from functools import wraps
from threading import Lock
from datetime import datetime, timedelta, timezone

from flask import current_app, jsonify, request
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.audit import log_action, now_utc
from backend.jumuiya.core.database import collection
from backend.jumuiya.core.permissions import current_user_id, require_authenticated, require_roles
from backend.revenue import revenue_bp
from backend.revenue.constants import CURRENCY_DEFAULT
from backend.revenue.money import MoneyValidationError, to_money
from backend.revenue.ledger import COLLECTION_NAME as REVENUE_TRANSACTIONS_COLLECTION, _ensure_indexes as _ensure_revenue_ledger_indexes
from backend.revenue.plans import get_plan, list_plans

SUBSCRIPTIONS_COLLECTION = "jumuiya_revenue_subscriptions"
PAYMENT_EVENTS_COLLECTION = "jumuiya_revenue_payment_events"
TRIALS_COLLECTION = "jumuiya_revenue_trials"

_SUBSCRIPTION_INDEX_LOCK = Lock()
_SUBSCRIPTION_INDEXES_READY = False
_PAYMENT_EVENT_INDEX_LOCK = Lock()
_PAYMENT_EVENT_INDEXES_READY = False

HUBS = {
    "shamba", "biashara", "elimu", "community", "smart_ai",
    "marketplace", "faith",
}
ADMIN_ROLES = ("admin", "platform_admin", "super_admin", "revelacode_admin")
PREMIUM_FEATURES = {
    "premium", "advanced_ai", "image_generation", "document_analysis",
    "voice_generation", "long_memory", "cloud_storage", "hybrid_sync", "advanced_analytics",
    "advanced_reports", "automation", "expanded_history", "seller_tools", "vision_analysis",
    # Faith-specific service contracts share the same central subscription/trial engine.
    "faith_courses", "faith_workspace", "faith_companion", "faith_group_tools",
}

# Paid tiers are allow-lists, not a global premium switch. Trial access is
# intentionally full-featured for that hub; paid subscriptions receive only
# the capabilities included in their exact plan.
HUB_PLAN_FEATURES = {
    "biashara": {
        "biashara_starter": {"premium", "advanced_reports", "seller_tools"},
        "biashara_pro": {"premium", "advanced_reports", "advanced_analytics", "automation", "expanded_history", "seller_tools"},
    },
    "elimu": {
        "elimu_small": {"premium"},
        "elimu_standard": {"premium", "advanced_reports"},
        "elimu_advanced": {"premium", "advanced_reports", "automation", "expanded_history"},
        "elimu_small_monthly": {"premium"},
        "elimu_standard_monthly": {"premium", "advanced_reports"},
        "elimu_advanced_monthly": {"premium", "advanced_reports", "automation", "expanded_history"},
        "elimu_small_term": {"premium"},
        "elimu_standard_term": {"premium", "advanced_reports"},
        "elimu_advanced_term": {"premium", "advanced_reports", "automation", "expanded_history"},
        "elimu_small_annual": {"premium"},
        "elimu_standard_annual": {"premium", "advanced_reports"},
        "elimu_advanced_annual": {"premium", "advanced_reports", "automation", "expanded_history"},
    },
    "shamba": {
        "shamba_plus": {"premium", "expanded_history"},
        "shamba_pro": {"premium", "expanded_history", "advanced_analytics", "automation"},
    },
}


def _as_utc(value):
    if value is None:
        return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _iso(value):
    normalized = _as_utc(value)
    return normalized.isoformat() if normalized else None


def _subscription_collection():
    global _SUBSCRIPTION_INDEXES_READY
    rows = collection(SUBSCRIPTIONS_COLLECTION)
    if not _SUBSCRIPTION_INDEXES_READY:
        with _SUBSCRIPTION_INDEX_LOCK:
            if not _SUBSCRIPTION_INDEXES_READY:
                rows.create_index(
                    [("provider", ASCENDING), ("provider_transaction_id", ASCENDING)],
                    unique=True,
                    name="uq_revenue_subscription_provider_transaction",
                )
                rows.create_index(
                    [("user_id", ASCENDING), ("hub", ASCENDING), ("ends_at", DESCENDING)],
                    name="ix_revenue_subscription_user_hub_end",
                )
                rows.create_index(
                    [("owner_type", ASCENDING), ("owner_id", ASCENDING), ("hub", ASCENDING), ("ends_at", DESCENDING)],
                    name="ix_revenue_subscription_owner_hub_end",
                )
                _SUBSCRIPTION_INDEXES_READY = True
    return rows


def _events_collection():
    global _PAYMENT_EVENT_INDEXES_READY
    rows = collection(PAYMENT_EVENTS_COLLECTION)
    if not _PAYMENT_EVENT_INDEXES_READY:
        with _PAYMENT_EVENT_INDEX_LOCK:
            if not _PAYMENT_EVENT_INDEXES_READY:
                rows.create_index(
                    [("provider", ASCENDING), ("provider_transaction_id", ASCENDING)],
                    unique=True,
                    name="uq_revenue_payment_event_provider_transaction",
                )
                rows.create_index(
                    [("created_at", DESCENDING)],
                    name="ix_revenue_payment_event_created",
                )
                _PAYMENT_EVENT_INDEXES_READY = True
    return rows


def _record_confirmed_revenue_transaction(event, plan, subscription):
    """Idempotently append a successful provider-confirmed payment to the shared ledger."""
    _ensure_revenue_ledger_indexes()
    rows = collection(REVENUE_TRANSACTIONS_COLLECTION)
    provider = str(event["provider"]).strip().lower()
    provider_transaction_id = str(event["provider_transaction_id"]).strip()
    user_id = str(event["user_id"]).strip()
    idempotency_key = "paid:" + hashlib.sha256(
        f"{provider}:{provider_transaction_id}".encode("utf-8")
    ).hexdigest()
    key_query = {"user_id": user_id, "idempotency_key": idempotency_key}
    existing = rows.find_one(key_query)
    if existing:
        if (
            existing.get("payment_confirmed") is True
            and existing.get("payment_provider") == provider
            and existing.get("provider_transaction_id") == provider_transaction_id
        ):
            received_receipt = str(event.get("receipt") or "").strip()
            stored_receipt = str(existing.get("receipt") or "").strip()
            # A server-side status query may confirm payment before the callback
            # carries its receipt. Allow only a missing/placeholder receipt to be
            # enriched later; never overwrite an already-recorded real receipt.
            if received_receipt and (
                not stored_receipt
                or stored_receipt == provider_transaction_id
                or stored_receipt == "PENDING_PROVIDER_RECEIPT"
            ):
                rows.update_one(
                    {"_id": existing["_id"]},
                    {"$set": {
                        "receipt": received_receipt[:128],
                        "receipt_updated_at": now_utc(),
                        "updated_at": now_utc(),
                    }},
                )
                existing["receipt"] = received_receipt[:128]
            elif received_receipt and stored_receipt and stored_receipt != received_receipt:
                raise RuntimeError("A different receipt is already attached to this verified provider payment.")
            return existing
        raise RuntimeError("The verified provider payment conflicts with an existing revenue ledger key.")

    now = now_utc()
    hub = str(plan.get("hub") or subscription.get("hub") or "").strip().lower()
    document = {
        "user_id": user_id,
        "owner_type": subscription.get("owner_type") or "user",
        "owner_id": str(subscription.get("owner_id") or user_id),
        "stream": hub,
        "plan_code": str(event["plan_code"]),
        "amount": str(event["amount"]),
        "currency": str(event["currency"]),
        "description": f"Verified subscription payment: {event['plan_code']}",
        "idempotency_key": idempotency_key,
        "request_fingerprint": hashlib.sha256(
            json.dumps({
                "provider": provider,
                "provider_transaction_id": provider_transaction_id,
                "user_id": user_id,
                "plan_code": str(event["plan_code"]),
                "amount": str(event["amount"]),
                "currency": str(event["currency"]),
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "status": "succeeded",
        "billing_enabled": True,
        "charge_attempted": True,
        "payment_confirmed": True,
        "payment_provider": provider,
        "provider_transaction_id": provider_transaction_id,
        "receipt": (str(event.get("receipt") or "").strip()[:128] or None),
        "paid_at": now,
        "subscription_id": str(subscription.get("_id", "")),
        "created_at": now,
        "updated_at": now,
        "source": "verified_provider_payment",
    }
    try:
        result = rows.insert_one(document)
        document["_id"] = result.inserted_id
    except DuplicateKeyError:
        existing = rows.find_one(key_query)
        if existing and (
            existing.get("payment_confirmed") is True
            and existing.get("payment_provider") == provider
            and existing.get("provider_transaction_id") == provider_transaction_id
        ):
            received_receipt = str(event.get("receipt") or "").strip()
            stored_receipt = str(existing.get("receipt") or "").strip()
            if received_receipt and (
                not stored_receipt
                or stored_receipt == provider_transaction_id
                or stored_receipt == "PENDING_PROVIDER_RECEIPT"
            ):
                rows.update_one(
                    {"_id": existing["_id"]},
                    {"$set": {
                        "receipt": received_receipt[:128],
                        "receipt_updated_at": now_utc(),
                        "updated_at": now_utc(),
                    }},
                )
                existing["receipt"] = received_receipt[:128]
            elif received_receipt and stored_receipt and stored_receipt != received_receipt:
                raise RuntimeError("A different receipt is already attached to this verified provider payment.")
            return existing
        raise RuntimeError("The verified payment could not be safely appended to the revenue ledger.") from None

    try:
        log_action(
            user_id=user_id,
            action="revenue.payment.verified",
            resource="revenue_transaction",
            resource_id=str(document["_id"]),
            metadata={
                "hub": hub,
                "plan_code": event["plan_code"],
                "provider": provider,
                "amount": event["amount"],
                "currency": event["currency"],
                "provider_transaction_id": provider_transaction_id,
            },
        )
    except Exception:
        current_app.logger.exception("Verified payment was recorded but the audit record could not be written")
    return document


def _public_subscription(row):
    status = str(row.get("status", "active"))
    now = _as_utc(now_utc())
    starts_at = _as_utc(row.get("starts_at"))
    ends_at = _as_utc(row.get("ends_at"))
    if status == "active" and ends_at and ends_at <= now:
        status = "expired"
    elif status == "active" and starts_at and starts_at > now:
        status = "scheduled"
    return {
        "id": str(row.get("_id", "")),
        "user_id": str(row.get("user_id", "")),
        "owner_type": row.get("owner_type") or "user",
        "owner_id": str(row.get("owner_id") or row.get("user_id") or ""),
        "hub": row.get("hub"),
        "plan_code": row.get("plan_code"),
        "provider": row.get("provider"),
        "provider_transaction_id": row.get("provider_transaction_id"),
        "amount": row.get("amount"),
        "currency": row.get("currency", CURRENCY_DEFAULT),
        "status": status,
        "starts_at": _iso(starts_at),
        "ends_at": _iso(ends_at),
        "interval": row.get("interval"),
        "storage_quota_gb": int((row.get("plan_snapshot") or {}).get("storage_quota_gb") or 0),
        "created_at": _iso(row.get("created_at")),
    }


def _active_subscription(user_id, hub, now=None):
    now = _as_utc(now or now_utc())
    rows = _subscription_collection().find({
        "user_id": str(user_id),
        "hub": {"$in": [hub, "all"]},
        "status": "active",
    }).sort("ends_at", DESCENDING)
    for row in rows:
        starts_at = _as_utc(row.get("starts_at"))
        ends_at = _as_utc(row.get("ends_at"))
        if starts_at and ends_at and starts_at <= now < ends_at:
            return row
    return None


def _active_owned_subscription(owner_type, owner_id, hub, now=None):
    """Resolve an active subscription owned by a tenant rather than its payer."""
    now = _as_utc(now or now_utc())
    rows = _subscription_collection().find({
        "owner_type": str(owner_type),
        "owner_id": str(owner_id),
        "hub": {"$in": [hub, "all"]},
        "status": "active",
    }).sort("ends_at", DESCENDING)
    for row in rows:
        starts_at = _as_utc(row.get("starts_at"))
        ends_at = _as_utc(row.get("ends_at"))
        if starts_at and ends_at and starts_at <= now < ends_at:
            return row
    return None


def resolve_entitlement(user_id, hub, feature="essential"):
    """Resolve an entitlement centrally; free essential access is never removed."""
    hub = str(hub or "").strip().lower()
    feature = str(feature or "essential").strip().lower()
    if hub not in HUBS:
        raise ValueError("Unsupported hub.")
    if feature not in PREMIUM_FEATURES | {"essential", "crop_stage_analysis"}:
        raise ValueError("Unsupported entitlement feature.")

    # Faith and Community are permanently free. Faith Hub uses an open-access
    # model; no course, workspace, AI companion, or group tool requires billing.
    if hub in {"community", "faith"}:
        return {
            "success": True,
            "user_id": str(user_id),
            "hub": hub,
            "feature": feature,
            "allowed": True,
            "tier": "free",
            "access": "free",
            "reason": "permanent_free_hub",
            "premium_access": True,
            "paid_subscription": False,
            "trial_status": "not_required",
            "trial": None,
            "subscription": None,
            "billing_enabled": False,
            "checkout_enabled": False,
        }

    now = _as_utc(now_utc())
    personal_subscription = _active_subscription(user_id, hub, now)
    subscription = personal_subscription
    if hub == "elimu":
        # Active school members inherit the institution's subscription. Legacy
        # user-owned Elimu subscriptions remain readable only when no school
        # context exists; a resolved school never falls back to the payer.
        subscription = None
        try:
            from backend.jumuiya.elimu.permissions import find_school_for_user
            school_id = find_school_for_user(user_id)
            subscription = (
                _active_owned_subscription("school", school_id, hub, now)
                if school_id
                else personal_subscription
            )
        except Exception:
            # Membership lookup errors fail closed for institutional paid access.
            subscription = None
    trial = collection(TRIALS_COLLECTION).find_one({"user_id": str(user_id), "hub": hub})
    trial_ends = _as_utc(trial.get("ends_at")) if trial else None
    trial_starts = _as_utc(trial.get("started_at")) if trial else None
    trial_active = bool(
        trial
        and str(trial.get("status") or "active").strip().lower() == "active"
        and trial_ends
        and trial_starts
        and trial_starts <= now < trial_ends
    )
    paid = bool(subscription)
    premium_access = paid or trial_active
    premium_feature = feature in PREMIUM_FEATURES
    allowed = True if not premium_feature else premium_access

    # Tiered Jumuiya plans are enforced server-side at each protected tool.
    # A successful payment grants the selected plan, not every premium feature
    # in the hub. Existing active trials still unlock the full hub trial.
    if premium_feature and hub in HUB_PLAN_FEATURES:
        if trial_active:
            allowed = True
        elif subscription:
            subscription_hub = str(subscription.get("hub") or hub).strip().lower()
            plan_code = str(subscription.get("plan_code") or "").strip().lower()
            if subscription_hub == "all":
                allowed = True
            else:
                allowed = feature in HUB_PLAN_FEATURES[hub].get(plan_code, set())
        else:
            allowed = False

    # Smart AI keeps a small permanent image allowance on the Free tier.
    # RevelaAI enforces the per-user daily cap before every provider call;
    # this entitlement only authorizes entry to that metered capability.
    free_image_allowance = hub == "smart_ai" and feature == "image_generation" and not premium_access
    if free_image_allowance:
        allowed = True

    if paid:
        tier = "paid"
        reason = "active_subscription"
    elif trial_active:
        tier = "trial"
        reason = "active_trial"
    else:
        tier = "free"
        reason = "free_tier"
    if premium_feature and not allowed:
        reason = "premium_entitlement_required"

    result = {
        "success": True,
        "user_id": str(user_id),
        "hub": hub,
        "feature": feature,
        "allowed": allowed,
        "tier": tier,
        "access": tier,
        "reason": "free_daily_allowance" if free_image_allowance else reason,
        "premium_access": premium_access,
        "free_allowance": free_image_allowance,
        "paid_subscription": paid,
        "trial_status": (
            "active" if trial_active else
            "expired" if trial else
            "not_started"
        ),
        "trial": {
            "started_at": _iso(trial_starts),
            "ends_at": _iso(trial_ends),
            "trial_days": int(trial.get("trial_days", 30)) if trial else 30,
        } if trial else None,
        "subscription": _public_subscription(subscription) if subscription else None,
        "billing_enabled": False,
        "checkout_enabled": False,
    }
    try:
        from backend.revenue.mpesa import checkout_is_production_configured
        result["billing_enabled"] = checkout_is_production_configured()
        result["checkout_enabled"] = result["billing_enabled"]
    except Exception:
        # Entitlement calculation remains authoritative; readiness is only a
        # display signal and must never grant access.
        result["billing_enabled"] = False
        result["checkout_enabled"] = False
    return result


def _error(message, status=400, code="invalid_request"):
    return jsonify({
        "success": False,
        "message": message,
        "error": {"message": message, "code": code},
        "code": code,
    }), status
@revenue_bp.get("/subscription/me")
@require_authenticated
def revenue_my_subscription():
    """Return the authenticated user's current paid premium entitlement summary."""
    user_id = str(current_user_id())
    active = {}
    for hub in sorted(HUBS - {"community", "faith"}):
        row = _active_subscription(user_id, hub)
        if row:
            active[str(row.get("_id", f"{hub}:{row.get('plan_code', '')}"))] = row

    subscriptions = [_public_subscription(row) for row in active.values()]
    subscriptions.sort(key=lambda item: item.get("ends_at") or "", reverse=True)
    primary = subscriptions[0] if subscriptions else None
    snapshot = {}
    if primary:
        row = next((item for item in active.values() if str(item.get("_id")) == primary["id"]), {})
        snapshot = row.get("plan_snapshot") if isinstance(row.get("plan_snapshot"), dict) else {}
    plan = None if not primary else {
        "code": primary.get("plan_code"),
        "name": snapshot.get("name") or primary.get("plan_code"),
        "hub": primary.get("hub"),
        "interval": snapshot.get("interval") or active[next(iter(active))].get("interval"),
    }
    return jsonify({
        "success": True,
        "isPremium": bool(subscriptions),
        "plan": plan,
        "expiresAt": primary.get("ends_at") if primary else None,
        "subscriptions": subscriptions,
    }), 200


def require_revenue_entitlement(hub, feature):
    """Protect a premium hub capability while preserving essential free access."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                entitlement = resolve_entitlement(current_user_id(), hub, feature)
            except ValueError as exc:
                return _error(str(exc), 400, "invalid_entitlement_request")
            except Exception:
                current_app.logger.exception(
                    "Could not resolve revenue entitlement | hub=%s feature=%s",
                    hub, feature,
                )
                return _error(
                    "Access could not be verified right now. Please retry.",
                    503,
                    "revenue_entitlement_unavailable",
                )
            if entitlement.get("allowed") is not True:
                return jsonify({
                    "success": False,
                    "code": "premium_entitlement_required",
                    "message": "Start this hub's free trial or subscribe to unlock this feature.",
                    "entitlement": entitlement,
                }), 402
            return fn(*args, **kwargs)
        return wrapper
    return decorator



def _read_verified_payment():
    """Validate a signed provider-adapter event; raw unsigned callbacks cannot activate access."""
    secret = os.getenv("REVENUE_PROVIDER_WEBHOOK_SECRET", "").strip()
    if len(secret) < 32:
        raise ValueError("Verified payment activation is not configured.")
    raw = request.get_data(cache=True, as_text=False)
    supplied = request.headers.get("X-Revenue-Signature", "").strip()
    if supplied.startswith("sha256="):
        supplied = supplied[7:]
    expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not supplied or not hmac.compare_digest(supplied.lower(), expected):
        raise PermissionError("Invalid provider signature.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("A valid JSON payment event is required.") from None
    if not isinstance(payload, dict):
        raise ValueError("A JSON object payment event is required.")
    required = {"provider", "provider_transaction_id", "user_id", "plan_code", "amount", "currency"}
    missing = required - set(payload)
    extra = set(payload) - (required | {"paid_at", "receipt", "metadata"})
    if missing or extra:
        raise ValueError(
            ("Missing fields: " + ", ".join(sorted(missing)) + ". ") if missing else
            ("Unsupported fields: " + ", ".join(sorted(extra)) + ".")
        )
    provider = str(payload["provider"]).strip().lower()
    allowed_providers = {
        item.strip().lower()
        for item in os.getenv("REVENUE_PAYMENT_PROVIDERS", "").split(",")
        if item.strip()
    }
    if provider not in allowed_providers:
        raise ValueError("This payment provider is not enabled.")
    transaction_id = str(payload["provider_transaction_id"]).strip()
    user_id = str(payload["user_id"]).strip()
    plan_code = str(payload["plan_code"]).strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{3,128}", transaction_id):
        raise ValueError("Invalid provider transaction reference.")
    if not user_id or len(user_id) > 128 or any(ord(ch) < 33 for ch in user_id):
        raise ValueError("Invalid user identifier.")
    if not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", plan_code) or len(plan_code) > 60:
        raise ValueError("Invalid plan code.")
    currency = str(payload["currency"]).strip().upper()
    if currency != CURRENCY_DEFAULT:
        raise ValueError(f"Only {CURRENCY_DEFAULT} payments are supported.")
    try:
        amount = to_money(payload["amount"], allow_zero=False)
    except MoneyValidationError:
        raise ValueError("The verified payment amount is invalid.") from None
    return {
        "provider": provider,
        "provider_transaction_id": transaction_id,
        "user_id": user_id,
        "plan_code": plan_code,
        "amount": f"{amount:.2f}",
        "currency": currency,
        "receipt": (str(payload.get("receipt") or "").strip()[:128] or None),
        "metadata": payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
    }


@revenue_bp.get("/admin/billing/status")
@require_authenticated
@require_roles(*ADMIN_ROLES)
def revenue_billing_status():
    """Report configuration state without leaking secrets or claiming checkout is live."""
    secret_ready = len(os.getenv("REVENUE_PROVIDER_WEBHOOK_SECRET", "").strip()) >= 32
    from backend.revenue.mpesa import checkout_configuration_status, checkout_is_configured, checkout_is_production_configured, _environment
    diagnostic = checkout_configuration_status()
    mpesa_ready = checkout_is_production_configured()
    mpesa_sandbox_ready = _environment() == "sandbox" and checkout_is_configured()
    providers = [
        item.strip().lower()
        for item in os.getenv("REVENUE_PAYMENT_PROVIDERS", "").split(",")
        if item.strip()
    ]
    return jsonify({
        "success": True,
        "billing_enabled": mpesa_ready,
        "checkout_enabled": mpesa_ready,
        "mpesa_checkout_enabled": mpesa_ready,
        "mpesa_sandbox_configured": mpesa_sandbox_ready,
        "provider_callback_enabled": secret_ready or mpesa_ready,
        "providers_allowed": providers,
        "activation_mode": "verified_provider_adapter_only",
        "mpesa_readiness": diagnostic,
        "blocking_reasons": diagnostic["blockers"],
        "message": (
            "Production Daraja checkout is configured. Only published, verified subscription prices can be charged."
            if mpesa_ready else
            "Daraja sandbox is configured for testing only; it cannot charge customers or activate live subscriptions."
            if mpesa_sandbox_ready else
            "Production Daraja checkout is disabled. See mpesa_readiness.checks and blocking_reasons for the exact missing configuration gates."
        ),
    }), 200


def subscription_duration_days(plan):
    """Resolve a bounded subscription term without trusting client input."""
    interval = str(plan.get("interval") or "").strip().lower()
    if interval == "month":
        return 30
    if interval == "year":
        return 365
    if interval == "term":
        try:
            raw_days = plan.get("duration_days")
            days = int(120 if raw_days in (None, "") else raw_days)
        except (TypeError, ValueError):
            raise ValueError("Invalid term duration.") from None
        if days < 1 or days > 180:
            raise ValueError("Term duration must be between 1 and 180 days.")
        return days
    raise ValueError("Unsupported subscription interval.")


def _subscription_plan_snapshot(plan):
    """Persist the purchased terms so later price edits cannot strand a paid customer."""
    return {
        "code": str(plan.get("code") or ""),
        "name": str(plan.get("name") or ""),
        "hub": str(plan.get("hub") or "").strip().lower(),
        "amount": str(plan.get("amount") or "0.00"),
        "currency": str(plan.get("currency") or CURRENCY_DEFAULT).upper(),
        "interval": str(plan.get("interval") or "").strip().lower(),
        "status": str(plan.get("status") or "").strip().lower(),
        "duration_days": int(plan.get("duration_days") or 0),
        "storage_quota_gb": int(plan.get("storage_quota_gb") or 0),
    }


def activate_verified_payment(event, plan_override=None):
    """Activate a subscription only after an upstream provider verified payment.

    The plan snapshot freezes the terms at checkout. Publishing a new price or
    pausing a plan while a customer is paying must not reject the payment they
    already initiated under the old published terms.
    """
    events = _events_collection()
    query = {
        "provider": event["provider"],
        "provider_transaction_id": event["provider_transaction_id"],
    }
    now = now_utc()
    existing = events.find_one(query)
    subs = _subscription_collection()

    snapshot = plan_override
    if not isinstance(snapshot, dict) and existing and isinstance(existing.get("plan_snapshot"), dict):
        snapshot = existing["plan_snapshot"]

    if not isinstance(snapshot, dict) and existing and existing.get("subscription_activated"):
        # Compatibility repair for historical records created before snapshots
        # were stored. Use the subscription's immutable charged terms.
        applied_subscription = subs.find_one(query)
        if applied_subscription:
            snapshot = {
                "code": applied_subscription.get("plan_code"),
                "name": "",
                "hub": applied_subscription.get("hub"),
                "amount": applied_subscription.get("amount"),
                "currency": applied_subscription.get("currency", CURRENCY_DEFAULT),
                "interval": applied_subscription.get("interval"),
                "status": "available",
            }

    if isinstance(snapshot, dict):
        plan = _subscription_plan_snapshot(snapshot)
    else:
        catalog_plan = get_plan(event["plan_code"])
        if not catalog_plan:
            return _error("The purchased plan does not exist.", 404, "plan_not_found")
        plan = _subscription_plan_snapshot(catalog_plan)

    if plan.get("code") != str(event["plan_code"]):
        return _error("The payment plan reference does not match the checkout snapshot.", 409, "plan_snapshot_mismatch")
    if plan.get("status") != "available":
        return _error("This plan was not published for paid checkout when the payment was initiated.", 409, "plan_not_purchasable")
    if plan.get("hub") not in HUBS:
        return _error("One-time campaigns are not subscription plans.", 400, "subscription_plan_required")
    if plan.get("interval") not in {"month", "term", "year"}:
        return _error("Only monthly, per-term and yearly subscriptions can activate hub access.", 400, "invalid_subscription_interval")

    try:
        expected = to_money(plan.get("amount"), allow_zero=False)
        received = to_money(event["amount"], allow_zero=False)
    except MoneyValidationError:
        return _error("The plan price or verified payment amount is invalid.", 409, "invalid_plan_price")
    if expected != received or plan.get("currency", CURRENCY_DEFAULT).upper() != str(event["currency"]).upper():
        return _error("Verified payment does not match the price snapshot for this checkout.", 409, "payment_amount_mismatch")

    if existing:
        # The provider transaction reference is immutable. Never reinterpret a
        # reused reference as another customer's payment or a different plan.
        for key in ("user_id", "owner_type", "owner_id", "plan_code", "amount", "currency"):
            if key in existing and str(existing.get(key)) != str(event.get(key)):
                return _error("The provider transaction reference conflicts with an existing payment event.", 409, "payment_event_conflict")
        canonical_event = dict(existing)
        canonical_event["receipt"] = (str(event.get("receipt") or existing.get("receipt") or "").strip()[:128] or None)
        canonical_event["metadata"] = existing.get("metadata") if isinstance(existing.get("metadata"), dict) else event.get("metadata", {})
    else:
        canonical_event = dict(event)
        canonical_event["receipt"] = (str(event.get("receipt") or "").strip()[:128] or None)
        canonical_event["plan_snapshot"] = plan

    if existing and existing.get("subscription_activated") is True:
        applied_subscription = subs.find_one(query)
        if not applied_subscription:
            return _error("The payment event is marked applied but its subscription record is missing. Support reconciliation is required.", 503, "subscription_record_missing")
        received_receipt = str(canonical_event.get("receipt") or "").strip()
        stored_receipt = str(applied_subscription.get("receipt") or "").strip()
        if received_receipt and (
            not stored_receipt
            or stored_receipt == str(canonical_event.get("provider_transaction_id") or "")
            or stored_receipt == "PENDING_PROVIDER_RECEIPT"
        ):
            subs.update_one(
                {"_id": applied_subscription["_id"]},
                {"$set": {"receipt": received_receipt[:128], "receipt_updated_at": now_utc()}},
            )
            applied_subscription["receipt"] = received_receipt[:128]
        try:
            _record_confirmed_revenue_transaction(canonical_event, plan, applied_subscription)
            from backend.revenue.accounting import post_subscription_payment
            post_subscription_payment(canonical_event, plan, applied_subscription)
        except Exception:
            current_app.logger.exception("Verified payment could not be reconciled into the revenue ledger")
            return _error("Payment was verified but the transaction history needs reconciliation. Retry status refresh; do not pay again.", 503, "revenue_ledger_reconciliation_pending")
        public_replay = _public_subscription(applied_subscription)
        events.update_one(query, {"$set": {
            "receipt": received_receipt[:128] if received_receipt else existing.get("receipt"),
            "subscription": public_replay,
            "updated_at": now_utc(),
        }})
        return jsonify({
            "success": True,
            "replayed": True,
            "subscription": public_replay,
            "message": "Verified payment already applied; any newly available receipt was reconciled.",
        }), 200

    if not existing:
        try:
            canonical_event.update({
                "status": "verified",
                "subscription_activated": False,
                "created_at": now,
                "updated_at": now,
            })
            events.insert_one(canonical_event)
        except DuplicateKeyError:
            # Another callback may have won the insert race. Re-read its
            # canonical snapshot and reconcile through the idempotent path.
            existing = events.find_one(query)
            if not existing:
                return _error("The verified payment could not be safely recorded. Retry status refresh; do not pay again.", 503, "payment_event_retry")
            for key in ("user_id", "owner_type", "owner_id", "plan_code", "amount", "currency"):
                if key in existing and str(existing.get(key)) != str(event.get(key)):
                    return _error("The provider transaction reference conflicts with an existing payment event.", 409, "payment_event_conflict")
            canonical_event = dict(existing)
            stored_snapshot = existing.get("plan_snapshot")
            if isinstance(stored_snapshot, dict):
                plan = _subscription_plan_snapshot(stored_snapshot)
            if existing.get("subscription_activated") is True:
                applied_subscription = subs.find_one(query)
                if not applied_subscription:
                    return _error("The payment event is marked applied but its subscription record is missing. Support reconciliation is required.", 503, "subscription_record_missing")
                try:
                    _record_confirmed_revenue_transaction(canonical_event, plan, applied_subscription)
                    from backend.revenue.accounting import post_subscription_payment
                    post_subscription_payment(canonical_event, plan, applied_subscription)
                except Exception:
                    current_app.logger.exception("Verified payment could not be reconciled into the revenue ledger")
                    return _error("Payment was verified but the transaction history needs reconciliation. Retry status refresh; do not pay again.", 503, "revenue_ledger_reconciliation_pending")
                return jsonify({"success": True, "replayed": True, "subscription": existing.get("subscription") or _public_subscription(applied_subscription)}), 200

    owner_type = str(canonical_event.get("owner_type") or "user")
    owner_id = str(canonical_event.get("owner_id") or canonical_event["user_id"])
    owner_query = (
        {"owner_type": owner_type, "owner_id": owner_id}
        if owner_type != "user"
        else {"user_id": str(canonical_event["user_id"])}
    )
    previous_ends = []
    for row in subs.find({
        **owner_query,
        "hub": plan["hub"],
        "status": "active",
    }):
        ends_at = _as_utc(row.get("ends_at"))
        if ends_at and ends_at > now:
            previous_ends.append(ends_at)
    starts_at = max([_as_utc(now), *previous_ends])
    interval = plan["interval"]
    try:
        duration_days = subscription_duration_days(plan)
    except ValueError:
        return _error("The subscription duration is invalid.", 409, "invalid_subscription_duration")
    ends_at = starts_at + timedelta(days=duration_days)
    subscription = {
        "user_id": str(canonical_event["user_id"]),
        "payer_user_id": str(canonical_event["user_id"]),
        "owner_type": owner_type,
        "owner_id": owner_id,
        "hub": plan["hub"],
        "plan_code": plan["code"],
        "provider": str(canonical_event["provider"]).lower(),
        "provider_transaction_id": str(canonical_event["provider_transaction_id"]),
        "receipt": (str(canonical_event.get("receipt") or "").strip()[:128] or None),
        "amount": f"{expected:.2f}",
        "currency": plan["currency"],
        "interval": interval,
        "status": "active",
        "starts_at": starts_at,
        "ends_at": ends_at,
        "created_at": now,
        "source": "verified_provider_adapter",
        "plan_snapshot": plan,
    }
    try:
        inserted = subs.insert_one(subscription)
        subscription["_id"] = inserted.inserted_id
    except DuplicateKeyError:
        applied_subscription = subs.find_one(query)
        if not applied_subscription:
            return _error("The payment was verified but subscription activation needs retry.", 503, "subscription_activation_retry")
        subscription = applied_subscription

    # The shared transaction-history entry must exist before the event is
    # marked complete. Retries can reconstruct the ledger entry from the snapshot.
    try:
        _record_confirmed_revenue_transaction(canonical_event, plan, subscription)
        from backend.revenue.accounting import post_subscription_payment
        post_subscription_payment(canonical_event, plan, subscription)
    except Exception:
        current_app.logger.exception("Subscription exists but verified payment ledger reconciliation failed")
        return _error("Payment was verified but the transaction history needs reconciliation. Retry status refresh; do not pay again.", 503, "revenue_ledger_reconciliation_pending")

    public = _public_subscription(subscription)
    events.update_one(query, {"$set": {
        "subscription_activated": True,
        "subscription": public,
        "plan_snapshot": plan,
        "updated_at": now_utc(),
    }})
    try:
        log_action(
            user_id=canonical_event["user_id"],
            action="revenue.subscription.activated",
            resource="revenue_subscription",
            resource_id=public["id"],
            metadata={
                "hub": public["hub"],
                "plan_code": public["plan_code"],
                "provider": canonical_event["provider"],
                "amount": canonical_event["amount"],
                "currency": canonical_event["currency"],
                "provider_transaction_id": canonical_event["provider_transaction_id"],
            },
        )
    except Exception:
        current_app.logger.exception("Subscription activated but the audit record could not be written")

    return jsonify({
        "success": True,
        "replayed": False,
        "subscription": public,
        "message": "Verified payment applied and subscription activated.",
    }), 201


@revenue_bp.post("/providers/verified-payment")
def revenue_verified_payment():
    """Activate a subscription only from a trusted, signed, provider-verified event.

    Provider adapters must verify the actual payment against the provider before
    signing and forwarding this canonical event. The endpoint does not accept a
    browser redirect as proof of payment.
    """
    try:
        event = _read_verified_payment()
    except PermissionError:
        return _error("The provider signature could not be verified.", 401, "invalid_provider_signature")
    except ValueError as exc:
        status = 503 if "not configured" in str(exc).lower() else 400
        return _error(str(exc), status, "payment_activation_not_configured" if status == 503 else "invalid_payment_event")

    return activate_verified_payment(event)

@revenue_bp.get("/elimu/school-billing")
@require_authenticated
def revenue_elimu_school_billing():
    """Return billing data for the authenticated officer's own Elimu institution."""
    user_id = str(current_user_id())
    try:
        from backend.jumuiya.elimu.permissions import (
            find_school_for_user,
            get_membership,
            has_permission,
        )
        school_id = find_school_for_user(user_id)
        member = get_membership(user_id, school_id) if school_id else None
        if not school_id or not has_permission(member, "subscription.manage"):
            return _error(
                "Institutional billing is available only to the School Owner, Principal or an authorised Director of Studies.",
                403,
                "school_billing_forbidden",
            )
        school = collection("jumuiya_schools").find_one({"$or": [
            {"_id": school_id},
            {"school_id": school_id},
        ]}) or {}
        rows = _subscription_collection().find({
            "owner_type": "school",
            "owner_id": str(school_id),
            "hub": "elimu",
        }).sort("created_at", DESCENDING)
        subscriptions = [_public_subscription(row) for row in rows.limit(50)]
        now = _as_utc(now_utc())
        active = next((
            item for item in subscriptions
            if item.get("status") == "active"
            and item.get("ends_at")
            and datetime.fromisoformat(item["ends_at"].replace("Z", "+00:00")) > now
        ), None)
        checkout_rows = collection("jumuiya_revenue_mpesa_checkouts").find({
            "beneficiary_type": "school",
            "beneficiary_id": str(school_id),
            "hub": "elimu",
        }).sort("created_at", DESCENDING)
        from backend.revenue.mpesa import _public_checkout, checkout_is_production_configured
        history = [_public_checkout(row) for row in checkout_rows.limit(50)]
        return jsonify({
            "success": True,
            "school": {
                "id": str(school_id),
                "name": str(school.get("name") or school.get("school_name") or "School"),
            },
            "subscription": active,
            "subscriptions": subscriptions,
            "payment_history": history,
            "plans": list_plans(hub="elimu"),
            "billing_enabled": checkout_is_production_configured(),
            "checkout_enabled": checkout_is_production_configured(),
            "billing_owner": "school",
            "payer_is_separate": True,
        }), 200
    except Exception:
        current_app.logger.exception("Failed to load Elimu institutional billing workspace")
        return _error("School billing information is temporarily unavailable.", 503, "school_billing_unavailable")


@revenue_bp.get("/subscriptions")
@require_authenticated
def revenue_my_subscriptions():
    """List the authenticated user's own subscriptions and their expiry state."""
    user_id = current_user_id()
    rows = _subscription_collection().find({"user_id": user_id}).sort("created_at", DESCENDING)
    items = [_public_subscription(row) for row in rows.limit(100)]
    return jsonify({"success": True, "items": items}), 200


@revenue_bp.get("/subscription/me")
@require_authenticated
def revenue_my_subscription_summary():
    """Return the current user's active premium state without exposing other accounts."""
    user_id = current_user_id()
    rows = _subscription_collection().find({"user_id": user_id}).sort("created_at", DESCENDING)
    items = [_public_subscription(row) for row in rows.limit(100)]
    now = _as_utc(now_utc())
    active = [
        item for item in items
        if item.get("status") == "active"
        and (not item.get("ends_at") or _as_utc(item.get("ends_at")) > now)
    ]
    current = active[0] if active else None
    plan = None
    if current:
        plan = {
            "code": current.get("plan_code"),
            "hub": current.get("hub"),
            "amount": current.get("amount"),
            "currency": current.get("currency", CURRENCY_DEFAULT),
            "interval": current.get("interval"),
        }
    return jsonify({
        "success": True,
        "isPremium": bool(current),
        "plan": plan,
        "expiresAt": current.get("ends_at") if current else None,
        "subscriptions": items,
    }), 200


@revenue_bp.get("/admin/checkouts")
@require_authenticated
@require_roles(*ADMIN_ROLES)
def revenue_admin_checkouts():
    """Expose a safe, paginated view of M-Pesa checkout states for reconciliation."""
    try:
        page = max(1, int(request.args.get("page", "1")))
        per_page = min(100, max(1, int(request.args.get("per_page", "25"))))
    except (TypeError, ValueError):
        return _error("Pagination values must be whole numbers.", 400, "invalid_pagination")

    query = {}
    hub = request.args.get("hub", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    supported_statuses = {
        "initiating", "pending", "callback_received", "awaiting_verification",
        "submission_unknown", "succeeded", "failed", "initiation_failed",
        "verified_activation_failed", "sandbox_verified",
    }
    if hub:
        if hub not in HUBS:
            return _error("Unsupported hub.", 400, "unsupported_hub")
        query["hub"] = hub
    if status:
        if status not in supported_statuses:
            return _error("Unsupported checkout status.", 400, "unsupported_status")
        query["status"] = status

    checkouts = collection("jumuiya_revenue_mpesa_checkouts")
    total = checkouts.count_documents(query)
    rows = checkouts.find(query).sort("created_at", DESCENDING).skip((page - 1) * per_page).limit(per_page)
    from backend.revenue.mpesa import _public_checkout
    items = [_public_checkout(row) for row in rows]
    return jsonify({
        "success": True,
        "items": items,
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "pages": (total + per_page - 1) // per_page,
        },
        "security_note": "Customer phone numbers and internal idempotency keys are not returned.",
    }), 200


@revenue_bp.get("/admin/subscriptions")
@require_authenticated
@require_roles(*ADMIN_ROLES)
def revenue_admin_subscriptions():
    try:
        page = max(1, int(request.args.get("page", "1")))
        per_page = min(100, max(1, int(request.args.get("per_page", "25"))))
    except (TypeError, ValueError):
        return _error("Pagination values must be whole numbers.", 400, "invalid_pagination")
    hub = request.args.get("hub", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    query = {}
    if hub:
        if hub not in HUBS:
            return _error("Unsupported hub.", 400, "unsupported_hub")
        query["hub"] = hub
    if status:
        if status not in {"active", "cancelled", "expired", "past_due"}:
            return _error("Unsupported subscription status.", 400, "unsupported_status")
        query["status"] = status
    rows = _subscription_collection()
    total = rows.count_documents(query)
    items = [
        _public_subscription(row)
        for row in rows.find(query).sort("created_at", DESCENDING).skip((page - 1) * per_page).limit(per_page)
    ]
    return jsonify({
        "success": True,
        "items": items,
        "pagination": {
            "page": page, "per_page": per_page, "total": total,
            "pages": (total + per_page - 1) // per_page,
        },
    }), 200


@revenue_bp.get("/admin/trials")
@require_authenticated
@require_roles(*ADMIN_ROLES)
def revenue_admin_trials():
    try:
        page = max(1, int(request.args.get("page", "1")))
        per_page = min(100, max(1, int(request.args.get("per_page", "25"))))
    except (TypeError, ValueError):
        return _error("Pagination values must be whole numbers.", 400, "invalid_pagination")
    trials = collection(TRIALS_COLLECTION)
    total = trials.count_documents({})
    items = []
    for row in trials.find({}).sort("started_at", DESCENDING).skip((page - 1) * per_page).limit(per_page):
        items.append({
            "id": str(row.get("_id", "")),
            "user_id": str(row.get("user_id", "")),
            "hub": row.get("hub"),
            "status": row.get("status", "active"),
            "started_at": _iso(row.get("started_at")),
            "ends_at": _iso(row.get("ends_at")),
            "trial_days": row.get("trial_days", 30),
        })
    return jsonify({
        "success": True,
        "items": items,
        "pagination": {
            "page": page, "per_page": per_page, "total": total,
            "pages": (total + per_page - 1) // per_page,
        },
    }), 200


STORAGE_PREFERENCES_COLLECTION = "jumuiya_revenue_storage_preferences"


def _storage_snapshot(user_id):
    """Return storage rights from the user's active RevelaAI subscription."""
    subscription = _active_subscription(str(user_id), "smart_ai")
    snapshot = subscription.get("plan_snapshot", {}) if subscription else {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    try:
        quota_gb = max(0, min(2048, int(snapshot.get("storage_quota_gb") or 0)))
    except (TypeError, ValueError):
        quota_gb = 0
    preference = collection(STORAGE_PREFERENCES_COLLECTION).find_one({"user_id": str(user_id)}) or {}
    mode = str(preference.get("mode") or "local").strip().lower()
    if mode not in {"local", "cloud", "hybrid"}:
        mode = "local"
    provider_configured = bool(os.getenv("CLOUDINARY_URL", "").strip()) or all(
        os.getenv(key, "").strip()
        for key in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET")
    )
    cloud_entitled = quota_gb > 0
    cloud_available = cloud_entitled and provider_configured
    if not cloud_available and mode != "local":
        mode = "local"
    return {
        "mode": mode,
        "local_storage_available": True,
        "cloud_storage_entitled": cloud_entitled,
        "cloud_storage_available": cloud_available,
        "hybrid_storage_available": cloud_available,
        "cloud_quota_gb": quota_gb,
        "cloud_quota_bytes": quota_gb * 1024 * 1024 * 1024,
        "subscription_plan": subscription.get("plan_code") if subscription else None,
        "subscription_ends_at": _iso(_as_utc(subscription.get("ends_at"))) if subscription else None,
        "provider_configured": provider_configured,
        "provider": "cloudinary" if provider_configured else None,
        "provider_note": (
            "Private Cloudinary storage is configured. Files use authenticated delivery and short-lived signed downloads."
            if provider_configured else
            "Cloud storage credentials must be configured before cloud uploads can be used."
        ),
    }


@revenue_bp.get("/storage/me")
@require_authenticated
def revenue_storage_me():
    """Return the authenticated user's local/cloud/hybrid storage entitlement."""
    return jsonify({"success": True, "storage": _storage_snapshot(current_user_id())}), 200


@revenue_bp.put("/storage/me")
@require_authenticated
def revenue_storage_update():
    """Persist the user's storage preference without silently moving files."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("A JSON request body is required.", 400, "invalid_json_body")
    mode = str(payload.get("mode") or "").strip().lower()
    if mode not in {"local", "cloud", "hybrid"}:
        return _error("Storage mode must be local, cloud or hybrid.", 400, "invalid_storage_mode")
    user_id = str(current_user_id())
    snapshot = _storage_snapshot(user_id)
    if mode in {"cloud", "hybrid"} and not snapshot["cloud_storage_entitled"]:
        return _error("An active RevelaAI plan with cloud-storage capacity is required.", 403, "cloud_storage_entitlement_required")
    if mode in {"cloud", "hybrid"} and not snapshot["cloud_storage_available"]:
        return _error("Cloud storage is not operational yet. Local storage remains available while private object storage is configured.", 503, "cloud_storage_provider_not_configured")
    now = now_utc()
    collection(STORAGE_PREFERENCES_COLLECTION).update_one(
        {"user_id": user_id},
        {"$set": {"mode": mode, "updated_at": now}, "$setOnInsert": {"created_at": now}},
        upsert=True,
    )
    log_action(
        user_id=user_id,
        action="revenue.storage.preference_updated",
        resource="storage_preference",
        resource_id=user_id,
        metadata={"mode": mode},
    )
    return jsonify({"success": True, "storage": _storage_snapshot(user_id)}), 200
