"""Pricing catalogue for Jumuiya OS Revenue Engine.

Static entries are safe defaults. Platform-admin-approved catalogue edits and
new plans are stored in MongoDB, but do not enable billing or entitlements.
"""

from __future__ import annotations

from backend.jumuiya.core.database import collection

PRICING_STATUS = "draft"
PLANS_COLLECTION = "jumuiya_revenue_plans"
BILLING_DISABLED_HUBS = {"faith"}

# These are proposed catalogue values, not approved live pricing. A plan must be
# explicitly published by a platform administrator before checkout can charge.
PLANS = [
    {
        "code": "free",
        "name": "Jumuiya Free",
        "hub": "all",
        "amount": "0.00",
        "currency": "KES",
        "interval": "month",
        "status": "available",
        "features": [
            "Essential hub features",
            "Basic records and management",
            "Limited Smart AI access",
            "Marketplace access",
        ],
    },
    {
        "code": "ai_plus",
        "name": "Smart AI Plus",
        "hub": "smart_ai",
        "amount": "199.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "storage_quota_gb": 10,
        "features": [
            "Higher AI usage allowance",
            "Expanded AI history",
            "Eligible advanced AI features",
            "10 GB private cloud storage",
            "Local, cloud or hybrid storage preference",
        ],
    },
    {
        "code": "ai_pro",
        "name": "Smart AI Pro",
        "hub": "smart_ai",
        "amount": "499.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "storage_quota_gb": 50,
        "features": [
            "Higher AI usage allowance",
            "Advanced AI tools",
            "Priority access where available",
            "50 GB private cloud storage",
            "Local, cloud or hybrid storage preference",
        ],
    },
    {
        "code": "shamba_plus",
        "name": "Shamba Plus",
        "hub": "shamba",
        "amount": "99.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": ["Enhanced farm records", "Additional farm alerts"],
    },
    {
        "code": "shamba_pro",
        "name": "Shamba Pro",
        "hub": "shamba",
        "amount": "299.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Advanced farm analytics",
            "Crop planning tools",
            "Automated farm workflows and alerts",
            "Available market insights",
        ],
    },
    {
        "code": "biashara_starter",
        "name": "Biashara Starter",
        "hub": "biashara",
        "amount": "199.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Expanded business reporting",
            "Additional inventory tools",
            "Business website builder with product and service storefront",

        ],
    },
    {
        "code": "biashara_pro",
        "name": "Biashara Pro",
        "hub": "biashara",
        "amount": "499.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Advanced sales analytics",
            "Recorded-sales demand and revenue forecasts",
            "Cost-based pricing and gross-margin recommendations",
            "Business insights",
            "Business website builder with product and service storefront",
        ],
    },
    {
        "code": "elimu_small",
        "name": "Elimu Small School (Legacy)",
        "hub": "elimu",
        "amount": "499.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "School administration features",
            "Plan-specific staff access",
        ],
    },
    {
        "code": "elimu_standard",
        "name": "Elimu Standard (Legacy)",
        "hub": "elimu",
        "amount": "1499.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Expanded school administration",
            "Additional reporting capabilities",
        ],
    },
    {
        "code": "elimu_advanced",
        "name": "Elimu Advanced (Legacy)",
        "hub": "elimu",
        "amount": "2999.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Advanced school administration",
            "Expanded reporting and controls",
        ],
    },


    {
        "code": "elimu_small_monthly", "name": "Elimu Small School — Monthly",
        "hub": "elimu", "amount": "1500.00", "currency": "KES",
        "interval": "month", "status": "available",
        "features": ["School administration features", "Plan-specific staff access"],
    },
    {
        "code": "elimu_standard_monthly", "name": "Elimu Growing School — Monthly",
        "hub": "elimu", "amount": "2500.00", "currency": "KES",
        "interval": "month", "status": "available",
        "features": ["Expanded school administration", "Additional reporting capabilities"],
    },
    {
        "code": "elimu_advanced_monthly", "name": "Elimu Established School — Monthly",
        "hub": "elimu", "amount": "4000.00", "currency": "KES",
        "interval": "month", "status": "available",
        "features": ["Advanced school administration", "Expanded reporting and controls"],
    },
    {
        "code": "elimu_small_term", "name": "Elimu Small School — Per Term",
        "hub": "elimu", "amount": "4500.00", "currency": "KES",
        "interval": "term", "duration_days": 120, "status": "available",
        "features": ["School administration features", "Plan-specific staff access"],
    },
    {
        "code": "elimu_standard_term", "name": "Elimu Growing School — Per Term",
        "hub": "elimu", "amount": "7500.00", "currency": "KES",
        "interval": "term", "duration_days": 120, "status": "available",
        "features": ["Expanded school administration", "Additional reporting capabilities"],
    },
    {
        "code": "elimu_advanced_term", "name": "Elimu Established School — Per Term",
        "hub": "elimu", "amount": "12000.00", "currency": "KES",
        "interval": "term", "duration_days": 120, "status": "available",
        "features": ["Advanced school administration", "Expanded reporting and controls"],
    },
    {
        "code": "elimu_small_annual", "name": "Elimu Small School — Annual",
        "hub": "elimu", "amount": "12000.00", "currency": "KES",
        "interval": "year", "status": "available",
        "features": ["School administration features", "Plan-specific staff access"],
    },
    {
        "code": "elimu_standard_annual", "name": "Elimu Growing School — Annual",
        "hub": "elimu", "amount": "20000.00", "currency": "KES",
        "interval": "year", "status": "available",
        "features": ["Expanded school administration", "Additional reporting capabilities"],
    },
    {
        "code": "elimu_advanced_annual", "name": "Elimu Established School — Annual",
        "hub": "elimu", "amount": "32000.00", "currency": "KES",
        "interval": "year", "status": "available",
        "features": ["Advanced school administration", "Expanded reporting and controls"],
    },
    {
        "code": "marketplace_starter",
        "name": "Marketplace Starter",
        "hub": "marketplace",
        "amount": "99.00",
        "currency": "KES",
        "interval": "month",
        "status": "proposed",
        "features": [
            "Marketplace seller profile and listing tools",
            "Product and service listing management",
            "Buyer inquiry handling",
        ],
    },
    {
        "code": "community_ads_campaign",
        "name": "Community Ads Campaign",
        "hub": "advertising",
        "amount": "100.00",
        "currency": "KES",
        "interval": "one_time",
        "status": "proposed",
        "features": [
            "Community advertising campaign request",
            "Ad creative and campaign details submitted for review",
            "Placement is not automatic; billing remains disabled",
        ],
    },
]

_EDITABLE_FIELDS = ("name", "amount", "interval", "duration_days", "storage_quota_gb", "status", "features", "best_value")


def _load_overrides():
    """Load admin-managed plan documents by code."""
    rows = collection(PLANS_COLLECTION).find({})
    return {
        str(row.get("code")): row
        for row in rows
        if row.get("code")
    }


def _is_paid_community_subscription(plan):
    """Community membership and hub access must never have a subscription fee."""
    if str(plan.get("hub") or "").strip().lower() != "community":
        return False
    if str(plan.get("interval") or "").strip().lower() not in {"month", "term", "year"}:
        return False
    try:
        from decimal import Decimal, InvalidOperation
        amount = Decimal(str(plan.get("amount", "0")))
    except (InvalidOperation, TypeError, ValueError):
        return False
    return amount > 0


def list_plans(hub=None, *, include_retired=False):
    """Return merged plan defaults and database-managed plans.

    The ``hub`` filter still includes the shared ``all`` plan. Retired plans
    are hidden from public catalogues by default but remain visible to admins.
    """
    normalized_hub = str(hub or "").strip().lower()
    overrides = _load_overrides()
    output = []
    known_codes = set()

    for base in PLANS:
        code = base["code"]
        known_codes.add(code)
        item = dict(base)
        override = overrides.get(code, {})

        for key in _EDITABLE_FIELDS:
            if key in override:
                item[key] = override[key]

        item["features"] = list(item.get("features") or [])
        item["best_value"] = bool(item.get("best_value", False))
        item["best_value"] = bool(item.get("best_value", False))
        if str(item.get("hub") or "").strip().lower() in BILLING_DISABLED_HUBS:
            continue
        if not include_retired and item.get("status") == "retired":
            continue
        if not include_retired and _is_paid_community_subscription(item):
            continue
        if normalized_hub and item["hub"] not in {normalized_hub, "all"}:
            continue
        output.append(item)

    # Admin-created plans not present in the static seed catalogue.
    for code, stored in overrides.items():
        if code in known_codes:
            continue
        item = {
            "code": code,
            "name": stored.get("name", code),
            "hub": stored.get("hub", "all"),
            "amount": stored.get("amount", "0.00"),
            "currency": "KES",
            "interval": stored.get("interval", "month"),
            "duration_days": stored.get("duration_days", 0),
            "storage_quota_gb": stored.get("storage_quota_gb", 0),
            "status": stored.get("status", "proposed"),
            "features": list(stored.get("features") or []),
            "best_value": bool(stored.get("best_value", False)),
            "best_value": bool(stored.get("best_value", False)),
        }
        if str(item.get("hub") or "").strip().lower() in BILLING_DISABLED_HUBS:
            continue
        if not include_retired and item["status"] == "retired":
            continue
        if not include_retired and _is_paid_community_subscription(item):
            continue
        if normalized_hub and item["hub"] not in {normalized_hub, "all"}:
            continue
        output.append(item)

    return output


def get_pricing_status():
    """Report whether any payable hub subscription is published."""
    for plan in list_plans():
        if (
            plan.get("hub") in {"shamba", "biashara", "elimu", "smart_ai", "marketplace"}
            and plan.get("status") == "available"
            and str(plan.get("interval", "")).lower() in {"month", "term", "year"}
            and str(plan.get("amount", "0")) not in {"0", "0.0", "0.00"}
        ):
            return "published"
    return PRICING_STATUS


def get_plan(plan_code):
    """Find a plan by stable code, including plans marked retired."""
    normalized_code = str(plan_code or "").strip().lower()
    for plan in list_plans(include_retired=True):
        if plan["code"] == normalized_code:
            return plan
    return None
