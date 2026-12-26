from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ReturnDocument

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.audit import log_action

from backend.jumuiya.shamba.models import (
    farmer_document,
    farm_document,
    crop_document,
    farm_activity_document,
    harvest_document,
)

from backend.jumuiya.shamba.farm_insights import (
    calculate_farm_health,
    calculate_crop_risk,
    calculate_yield_analysis,
    calculate_crop_financials,
    weather_snapshot,
    market_snapshot,
    recommendation_document,
    alert_document,
    farm_insight_document,
    build_ai_farm_context,
    build_dashboard_summary,
)


# ============================================================
# COLLECTIONS
# ============================================================

FARMERS = "jumuiya_farmers"
FARMS = "jumuiya_farms"
CROPS = "jumuiya_crops"
ACTIVITIES = "jumuiya_farm_activities"
HARVESTS = "jumuiya_harvests"

INSIGHTS = "jumuiya_farm_insights"
RECOMMENDATIONS = "jumuiya_farm_recommendations"
ALERTS = "jumuiya_farm_alerts"
SOIL_TESTS = "jumuiya_shamba_soil_tests"


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def clean_id(value: Any) -> str:
    """
    Safely convert Mongo/ObjectId values into strings.
    """
    if isinstance(value, ObjectId):
        return str(value)

    if value is None:
        return ""

    return str(value)


def object_id(value: Any) -> ObjectId:
    """
    Convert a value into ObjectId or raise a clean API error.
    """
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError, ValueError):
        raise APIError(
            "Invalid resource identifier.",
            400,
            "invalid_id",
        )


def _json_safe(value: Any) -> Any:
    """
    Recursively convert MongoDB/Python values into
    frontend-safe JSON-compatible values.

    Handles:
      - ObjectId
      - datetime
      - dictionaries
      - lists
      - tuples
      - sets
    """

    if isinstance(value, ObjectId):
        return str(value)

    if isinstance(value, datetime):
        return value.isoformat()

    if isinstance(value, dict):
        result = {}

        for key, item in value.items():
            safe_key = "id" if key == "_id" else str(key)
            result[safe_key] = _json_safe(item)

        return result

    if isinstance(value, (list, tuple, set)):
        return [
            _json_safe(item)
            for item in value
        ]

    return value


def serialise(document: Any) -> Any:
    """
    Recursively convert Mongo/Python values into
    frontend-safe JSON data.
    """

    if document is None:
        return None

    return _json_safe(document)


def serialise_many(documents: list[dict]) -> list[dict]:
    return [
        serialise(document)
        for document in documents
        if document
    ]


def serialise_many(documents: list[dict]) -> list[dict]:
    return [
        serialise(document)
        for document in documents
        if document
    ]


def _collection(name: str):
    return collection(name)


def _owner_filter(user_id: str) -> dict:
    return {
        "owner_user_id": str(user_id),
    }


def _farm_filter(user_id: str, farm_id: str) -> dict:
    owner_id = str(user_id)
    return {
        "$and": [
            {
                "$or": [
                    {"owner_user_id": owner_id},
                    {"user_id": owner_id},
                    {"farmer_user_id": owner_id},
                    {"created_by_user_id": owner_id},
                ]
            },
            {"_id": object_id(farm_id)},
            {"status": {"$ne": "deleted"}},
        ]
    }


def _crop_filter(
    user_id: str,
    farm_id: str,
    crop_id: str | None = None,
) -> dict:
    query = {
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
    }

    if crop_id:
        query["_id"] = object_id(crop_id)

    return query


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, ""):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value in (None, ""):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _list(value: Any) -> list:
    if value is None:
        return []

    if isinstance(value, list):
        return value

    if isinstance(value, tuple):
        return list(value)

    return [value]


def _status_value(document: dict, default: str = "") -> str:
    value = document.get("status", default)

    if value is None:
        return default

    return str(value).strip().lower()


# ============================================================
# FARMER PROFILE
# ============================================================

def _farmer_profile_response(document: dict | None) -> dict | None:
    """Expose additive, safe status aliases while retaining existing wire fields."""
    if not document:
        return None
    result = serialise(document)
    if not isinstance(result, dict):
        return result
    status = str(result.get("verification_status") or "not_submitted").strip().lower()
    result.setdefault("verification_review_notes", "")
    result.setdefault("profile_completed", False)
    result["submitted_at"] = result.get("verification_submitted_at")
    result["reviewed_at"] = result.get("verification_reviewed_at")
    result["review_notes"] = result.get("verification_review_notes") or ""
    result["verified_at"] = (
        result.get("verification_reviewed_at") if status in {"approved", "verified"} else None
    )
    result["review_required"] = status in {"pending", "more_info"}
    result["verification_status_display"] = "verified" if status in {"approved", "verified"} else status
    return result


def _farmer_payload_matches(existing: dict, payload: dict) -> bool:
    """Compare normalized submitted fields for idempotent pending submissions."""
    list_fields = {"primary_crops", "livestock"}
    boolean_fields = {"irrigation_available", "gps_consent", "declaration", "privacy_consent"}
    optional_text_fields = {
        "preferred_contact_method", "sub_county", "village", "location",
        "farm_name", "soil_type", "water_source", "primary_goal", "target_market",
        "crop_evidence_file_id", "crop_evidence_filename", "crop_evidence_content_type",
        "description", "farm_size_unit", "location_source", "location_precision",
    }
    optional_numeric_fields = {"farm_size", "latitude", "longitude", "location_accuracy"}
    for key, value in payload.items():
        if key == "intent":
            continue
        old = existing.get(key)
        if key in list_fields:
            old = old or []
        elif key in boolean_fields:
            old = _normalise_bool(old)
        elif key in optional_text_fields:
            old = "" if old is None else str(old)
            value = "" if value is None else str(value)
        elif key in optional_numeric_fields:
            if value is None and old in (None, "", 0, 0.0):
                continue
            if old is None and value in ("", None):
                continue
            try:
                old = float(old) if old not in (None, "") else None
                value = float(value) if value not in (None, "") else None
            except (TypeError, ValueError):
                return False
        if old != value:
            return False
    return True


def _normalise_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def get_farmer(user_id: str) -> dict | None:
    """Return the single farmer profile, including a safe default for legacy records."""
    document = _collection(FARMERS).find_one({
        "$or": [
            {"owner_user_id": str(user_id)},
            {"user_id": str(user_id)},
        ],
        "status": {"$ne": "deleted"},
    }, sort=[("updated_at", -1), ("created_at", -1)])

    if not document:
        return None

    # Legacy profiles predate mandatory manual review and are NOT silently approved.
    document.setdefault("verification_status", "not_submitted")
    document.setdefault("verification_review_notes", "")
    document.setdefault("profile_completed", False)
    return _farmer_profile_response(document)


def create_or_update_farmer(user_id: str, payload: dict) -> dict:
    """Save a Shamba draft or submit one review case; only admin review grants approval."""
    now = now_utc()
    payload = dict(payload or {})
    intent = str(payload.pop("intent", "submit") or "submit").strip().lower()
    if intent not in {"draft", "submit"}:
        raise APIError("Profile intent must be draft or submit.", 422, "invalid_farmer_profile_intent")

    query = {
        "$or": [
            {"owner_user_id": str(user_id)},
            {"user_id": str(user_id)},
        ],
        "status": {"$ne": "deleted"},
    }
    existing = _collection(FARMERS).find_one(query, sort=[("updated_at", -1), ("created_at", -1)])
    current_status = str((existing or {}).get("verification_status") or "not_submitted").strip().lower()

    # A pending case cannot be edited into or out of the queue. A repeated identical
    # submit is idempotent; changed fields require the reviewer to finish first.
    if existing and current_status == "pending":
        if intent == "submit" and _farmer_payload_matches(existing, payload):
            return _farmer_profile_response(existing)
        raise APIError(
            "This farmer profile is already awaiting review. Wait for the review decision before editing or submitting it again.",
            409,
            "farmer_profile_under_review",
            {"verification_status": "pending", "submitted_at": existing.get("verification_submitted_at")},
        )

    required = ("farmer_name", "phone", "county", "town")
    profile_completed = all(str(payload.get(key, "")).strip() for key in required)
    verification_required = required + ("soil_type", "crop_evidence_file_id")
    if intent == "submit" and (
        not profile_completed
        or not payload.get("primary_crops")
        or not all(str(payload.get(key, "")).strip() for key in verification_required)
    ):
        raise APIError(
            "Complete your farmer details, farming type, at least one crop, soil type and crop/farm evidence before submission.",
            422,
            "farmer_profile_incomplete",
        )

    history = list((existing or {}).get("verification_history") or [])
    if existing and current_status in {"approved", "verified", "rejected", "more_info"}:
        reviewed_at = existing.get("verification_reviewed_at")
        if reviewed_at or existing.get("verification_review_notes"):
            history.append({
                "status": current_status,
                "reviewer_user_id": str(existing.get("verification_reviewer_user_id") or ""),
                "reviewed_at": reviewed_at,
                "review_notes": str(existing.get("verification_review_notes") or "")[:800],
                "superseded_at": now,
            })
            history = history[-20:]

    status = "draft" if intent == "draft" else "pending"
    update = {
        **payload,
        "owner_user_id": str(user_id),
        "user_id": str(user_id),
        "profile_completed": profile_completed,
        "verification_status": status,
        "verification_submitted_at": now if intent == "submit" else None,
        "verification_review_notes": "",
        "verification_reviewer_user_id": None,
        "verification_reviewed_at": None,
        "verification_history": history,
        "review_required": intent == "submit",
        "updated_at": now,
        "status": "active",
    }

    if existing:
        result = _collection(FARMERS).find_one_and_update(
            {"_id": existing["_id"]},
            {"$set": update},
            return_document=ReturnDocument.AFTER,
        )
        log_action(
            user_id,
            "shamba_farmer_draft_saved" if intent == "draft" else "shamba_farmer_submitted_for_review",
            {"farmer_id": clean_id(existing["_id"]), "verification_status": status},
        )
        return _farmer_profile_response(result)

    document = farmer_document(user_id, {**payload, "intent": intent})
    document["profile_completed"] = profile_completed
    document["review_required"] = intent == "submit"
    document["created_at"] = now
    document["updated_at"] = now
    result = _collection(FARMERS).insert_one(document)
    created_profile = _collection(FARMERS).find_one({"_id": result.inserted_id})
    log_action(
        user_id,
        "shamba_farmer_draft_created" if intent == "draft" else "shamba_farmer_created_for_review",
        {"farmer_id": clean_id(result.inserted_id), "verification_status": status},
    )
    return _farmer_profile_response(created_profile)


def list_farmer_verification_queue() -> list[dict]:
    """Pending or more-information farmer profiles for authorized administrators."""
    items = list(
        _collection(FARMERS)
        .find({"verification_status": {"$in": ["pending", "more_info"]}, "status": {"$ne": "deleted"}})
        .sort("verification_submitted_at", 1)
        .limit(200)
    )
    return serialise_many(items)


def review_farmer_profile(farmer_id: str, reviewer_user_id: str, payload: dict) -> dict:
    """Apply an authenticated administrator decision to a farmer profile."""
    target_id = object_id(farmer_id)
    farmer = _collection(FARMERS).find_one({"_id": target_id, "status": {"$ne": "deleted"}})
    if not farmer:
        raise APIError("Farmer profile not found.", 404, "farmer_profile_not_found")

    owner_id = str(farmer.get("owner_user_id") or farmer.get("user_id") or "")
    if owner_id and owner_id == str(reviewer_user_id):
        raise APIError("You cannot review your own farmer profile.", 403, "farmer_self_review_forbidden")

    decision = payload["decision"]
    if decision == "approved":
        required = ("farmer_name", "phone", "county", "town", "soil_type", "crop_evidence_file_id")
        if (
            not all(str(farmer.get(key, "")).strip() for key in required)
            or not farmer.get("primary_crops")
        ):
            raise APIError("This profile is incomplete and cannot be approved.", 422, "farmer_profile_incomplete")

    now = now_utc()
    update = {
        "verification_status": decision,
        "verification_review_notes": payload.get("review_notes", ""),
        "verification_reviewer_user_id": str(reviewer_user_id),
        "verification_reviewed_at": now,
        "updated_at": now,
    }
    updated = _collection(FARMERS).find_one_and_update(
        {"_id": target_id},
        {"$set": update},
        return_document=ReturnDocument.AFTER,
    )
    log_action(reviewer_user_id, "shamba_farmer_profile_reviewed", {
        "farmer_id": str(target_id),
        "owner_user_id": str(farmer.get("owner_user_id") or farmer.get("user_id") or ""),
        "decision": decision,
    })
    return _farmer_profile_response(updated)


# ============================================================
# FARMS
# ============================================================

def create_farm(user_id: str, payload: dict) -> dict:
    """Create a farm only after the owner's Shamba profile is approved."""
    farmer = get_farmer(user_id)
    if not farmer or str(farmer.get("verification_status") or "").lower() not in {"approved", "verified"}:
        state = (farmer or {}).get("verification_status", "not_submitted")
        raise APIError(
            "Submit a complete Shamba farmer profile and wait for administrator approval before adding a farm.",
            403,
            "farmer_profile_verification_required",
            {"verification_status": state},
        )

    document = farm_document(user_id, payload)
    document["farmer_profile_id"] = clean_id(farmer.get("id") or farmer.get("_id"))
    now = now_utc()
    document.setdefault("created_at", now)
    document.setdefault("updated_at", now)
    document.setdefault("status", "active")

    result = _collection(FARMS).insert_one(document)
    farm = _collection(FARMS).find_one({"_id": result.inserted_id})
    log_action(user_id, "shamba_farm_created", {
        "farm_id": clean_id(result.inserted_id),
        "farmer_profile_id": clean_id(farmer.get("id") or farmer.get("_id")),
    })
    return serialise(farm)


def list_farms(user_id: str) -> list[dict]:
    owner_id = str(user_id)
    farms = list(
        _collection(FARMS)
        .find(
            {
                "$and": [
                    {
                        "$or": [
                            {"owner_user_id": owner_id},
                            {"user_id": owner_id},
                            {"farmer_user_id": owner_id},
                            {"created_by_user_id": owner_id},
                        ]
                    },
                    {"status": {"$ne": "deleted"}},
                ]
            }
        )
        .sort("created_at", -1)
    )

    return serialise_many(farms)


def get_farm(
    user_id: str,
    farm_id: str,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    return serialise(farm)


def update_farm(
    user_id: str,
    farm_id: str,
    payload: dict,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    update = {
        **payload,
        "updated_at": now_utc(),
    }

    result = _collection(FARMS).find_one_and_update(
        _farm_filter(user_id, farm_id),
        {
            "$set": update,
        },
        return_document=ReturnDocument.AFTER,
    )

    log_action(
        user_id,
        "shamba_farm_updated",
        {
            "farm_id": str(farm_id),
        },
    )

    return serialise(result)


def delete_farm(
    user_id: str,
    farm_id: str,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    result = _collection(FARMS).find_one_and_update(
        _farm_filter(user_id, farm_id),
        {
            "$set": {
                "status": "deleted",
                "updated_at": now_utc(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )

    log_action(
        user_id,
        "shamba_farm_deleted",
        {
            "farm_id": str(farm_id),
        },
    )

    return serialise(result)


# ============================================================
# FARM LOCATION
# ============================================================

def update_farm_location(
    user_id: str,
    farm_id: str,
    *,
    latitude: Any,
    longitude: Any,
    accuracy: Any = None,
    source: str = "browser_gps",
    county: str | None = None,
    town: str | None = None,
    location: str | None = None,
) -> dict:
    """
    Persist the farmer's best available GPS position.

    This is a coordinate fix, not a farm-boundary measurement.
    """

    lat = _safe_float(latitude)
    lng = _safe_float(longitude)

    if lat < -90 or lat > 90:
        raise APIError(
            "Latitude must be between -90 and 90.",
            422,
            "invalid_latitude",
        )

    if lng < -180 or lng > 180:
        raise APIError(
            "Longitude must be between -180 and 180.",
            422,
            "invalid_longitude",
        )

    update = {
        "latitude": lat,
        "longitude": lng,
        "location_accuracy": (
            _safe_float(accuracy)
            if accuracy is not None
            else None
        ),
        "location_source": source or "browser_gps",
        "updated_at": now_utc(),
    }

    if county is not None:
        update["county"] = county

    if town is not None:
        update["town"] = town

    if location is not None:
        update["location"] = location

    result = _collection(FARMS).find_one_and_update(
        _farm_filter(user_id, farm_id),
        {
            "$set": update,
        },
        return_document=ReturnDocument.AFTER,
    )

    if not result:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    log_action(
        user_id,
        "shamba_farm_location_updated",
        {
            "farm_id": str(farm_id),
            "location_source": source,
        },
    )

    return serialise(result)


# ============================================================
# CROPS
# ============================================================

def create_crop(
    user_id: str,
    farm_id: str,
    payload: dict,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    plot_id = str(payload.get("plot_id") or "").strip()
    if plot_id:
        plot = _collection("jumuiya_shamba_plots").find_one({
            "_id": object_id(plot_id),
            "owner_user_id": str(user_id),
            "farm_id": str(farm_id),
            "status": {"$nin": ["deleted", "archived"]},
        })
        if not plot:
            raise APIError("Plot not found or unavailable in this farm.", 404, "plot_not_found")

    document = crop_document(
        user_id=str(user_id),
        farm_id=str(farm_id),
        data=payload,
    )

    now = now_utc()

    document.setdefault("created_at", now)
    document.setdefault("updated_at", now)
    document.setdefault("status", "growing")

    result = _collection(CROPS).insert_one(document)

    crop = _collection(CROPS).find_one(
        {"_id": result.inserted_id}
    )

    log_action(
        user_id,
        "shamba_crop_created",
        {
            "farm_id": str(farm_id),
            "crop_id": clean_id(result.inserted_id),
        },
    )

    return serialise(crop)


def update_crop(
    user_id: str,
    farm_id: str,
    crop_id: str,
    payload: dict,
) -> dict:
    """Update mutable crop planning fields within an owned farm."""
    farm = _collection(FARMS).find_one(_farm_filter(user_id, farm_id))
    if not farm:
        raise APIError("Farm not found.", 404, "farm_not_found")

    allowed = {
        "name", "variety", "season", "area", "area_unit", "plot_id",
        "planting_date", "expected_harvest_date", "status", "notes",
        "seed_source", "seed_quantity", "seed_unit", "planting_method",
        "expected_yield", "expected_yield_unit", "lifecycle_stage",
    }
    update = {key: value for key, value in dict(payload or {}).items() if key in allowed}
    if "plot_id" in update and update["plot_id"]:
        plot = _collection("jumuiya_shamba_plots").find_one({
            "_id": object_id(update["plot_id"]),
            "owner_user_id": str(user_id),
            "farm_id": str(farm_id),
            "status": {"$nin": ["deleted", "archived"]},
        })
        if not plot:
            raise APIError("Plot not found or unavailable in this farm.", 404, "plot_not_found")
    if not update:
        raise APIError("No valid crop fields were supplied.", 422, "empty_crop_update")

    result = _collection(CROPS).find_one_and_update(
        _crop_filter(user_id, farm_id, crop_id),
        {"$set": {**update, "updated_at": now_utc()}},
        return_document=ReturnDocument.AFTER,
    )
    if not result:
        raise APIError("Crop not found in this farm.", 404, "crop_not_found")

    log_action(user_id, "shamba_crop_updated", {
        "farm_id": str(farm_id),
        "crop_id": clean_id(result.get("_id")),
    })
    return serialise(result)


def list_crops(
    user_id: str,
    farm_id: str,
    status: str | None = None,
) -> list[dict]:
    query = _crop_filter(user_id, farm_id)

    if status:
        query["status"] = status

    crops = list(
        _collection(CROPS)
        .find(query)
        .sort("created_at", -1)
    )

    return serialise_many(crops)


def get_crop(
    user_id: str,
    farm_id: str,
    crop_id: str,
) -> dict:
    crop = _collection(CROPS).find_one(
        _crop_filter(
            user_id,
            farm_id,
            crop_id,
        )
    )

    if not crop:
        raise APIError(
            "Crop not found.",
            404,
            "crop_not_found",
        )

    return serialise(crop)


# ============================================================
# FARM ACTIVITIES
# ============================================================

def create_activity(
    user_id: str,
    farm_id: str,
    payload: dict,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    document = farm_activity_document(
        owner_user_id=str(user_id),
        farm_id=str(farm_id),
        **payload,
    )

    now = now_utc()

    document.setdefault("created_at", now)
    document.setdefault("updated_at", now)

    result = _collection(ACTIVITIES).insert_one(document)

    activity = _collection(ACTIVITIES).find_one(
        {"_id": result.inserted_id}
    )

    log_action(
        user_id,
        "shamba_activity_created",
        {
            "farm_id": str(farm_id),
            "activity_id": clean_id(result.inserted_id),
        },
    )

    return serialise(activity)


def list_activities(
    user_id: str,
    farm_id: str,
) -> list[dict]:
    activities = list(
        _collection(ACTIVITIES)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": str(farm_id),
            }
        )
        .sort("activity_date", -1)
    )

    return serialise_many(activities)


# ============================================================
# HARVESTS
# ============================================================

def create_harvest(
    user_id: str,
    farm_id: str,
    payload: dict,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    document = harvest_document(
        owner_user_id=str(user_id),
        farm_id=str(farm_id),
        **payload,
    )

    now = now_utc()

    document.setdefault("created_at", now)
    document.setdefault("updated_at", now)

    # Keep sold inventory internally consistent.
    quantity = _safe_float(document.get("quantity"))
    document.setdefault("sold_quantity", 0)
    document.setdefault(
        "remaining_quantity",
        quantity,
    )

    result = _collection(HARVESTS).insert_one(document)

    harvest = _collection(HARVESTS).find_one(
        {"_id": result.inserted_id}
    )

    log_action(
        user_id,
        "shamba_harvest_created",
        {
            "farm_id": str(farm_id),
            "harvest_id": clean_id(result.inserted_id),
        },
    )

    return serialise(harvest)


def list_harvests(
    user_id: str,
    farm_id: str,
) -> list[dict]:
    harvests = list(
        _collection(HARVESTS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": str(farm_id),
            }
        )
        .sort("harvest_date", -1)
    )

    return serialise_many(harvests)


# ============================================================
# WEATHER
# ============================================================

def _normalise_weather(
    farm: dict,
) -> dict:
    raw = (
        farm.get("weather_snapshot")
        or farm.get("weather")
        or farm.get("current_weather")
        or {}
    )

    if not isinstance(raw, dict):
        raw = {}

    return weather_snapshot(
        temperature=raw.get("temperature"),
        humidity=raw.get("humidity"),
        rainfall=raw.get("rainfall"),
        rainfall_probability=raw.get(
            "rainfall_probability"
        ),
        wind_speed=raw.get("wind_speed"),
        condition=raw.get("condition", ""),
        forecast_date=raw.get("forecast_date"),
    )


def _weather_available(
    weather: dict,
) -> bool:
    fields = (
        "temperature",
        "humidity",
        "rainfall",
        "rainfall_probability",
        "wind_speed",
        "condition",
    )

    return any(
        weather.get(field) not in (None, "")
        for field in fields
    )


def get_weather(
    user_id: str,
    farm_id: str,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    weather = _normalise_weather(farm)

    return serialise({
        "farm_id": str(farm["_id"]),
        "location": {
            "county": farm.get("county", ""),
            "town": farm.get("town", ""),
            "location": farm.get("location", ""),
            "latitude": farm.get("latitude"),
            "longitude": farm.get("longitude"),
            "accuracy": farm.get("location_accuracy"),
        },
        "available": _weather_available(weather),
        "weather": weather,
        "last_synced": farm.get("last_weather_sync"),
    })


# ============================================================
# MARKET
# ============================================================

def _normalise_market(
    farm: dict,
) -> list[dict]:
    raw = (
        farm.get("market_snapshot")
        or farm.get("market")
        or []
    )

    if isinstance(raw, dict):
        raw = [raw]

    if not isinstance(raw, list):
        return []

    results = []

    for item in raw:
        if not isinstance(item, dict):
            continue

        crop_name = str(
            item.get("crop_name")
            or item.get("crop")
            or ""
        ).strip()

        if not crop_name:
            continue

        results.append(
            market_snapshot(
                crop_name=crop_name,
                price=item.get("price", 0),
                previous_price=item.get(
                    "previous_price",
                    0,
                ),
                unit=item.get("unit", "kg"),
                market=item.get("market", ""),
                currency=item.get(
                    "currency",
                    "KES",
                ),
                demand_score=item.get(
                    "demand_score",
                    50,
                ),
            )
        )

    return results


def get_market(
    user_id: str,
    farm_id: str,
    *,
    refresh: bool = False,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    # Market intelligence is an optional integration for this request.
    # Keep it lazy so core Shamba services (including offline sync and
    # plot/crop operations) do not import the HTTP market-data stack.
    from backend.jumuiya.biashara.intelligence.services.market_data_service import get_market_signals

    # Shamba uses the shared Kenya Agricultural Market Information
    # System (KAMIS) feed. Farmer marketplace listings are not
    # benchmark market observations and must never be substituted.
    snapshot = get_market_signals(refresh=refresh)
    sources = snapshot.get("sources") or {}
    kamis_source = sources.get("kamis") or {}
    raw_observations = (snapshot.get("raw") or {}).get("kamis") or []

    farmer_profile = get_farmer(user_id) or {}
    county = str(farm.get("county") or farmer_profile.get("county") or "").strip()
    town = str(
        farm.get("town")
        or farmer_profile.get("town")
        or farm.get("location")
        or farmer_profile.get("location")
        or ""
    ).strip()
    local_observations = []
    for item in raw_observations:
        if not isinstance(item, dict):
            continue
        observed_county = str(item.get("county") or "").strip()
        observed_market = str(item.get("market") or "").strip()
        county_match = bool(county and observed_county and observed_county.casefold() == county.casefold())
        town_match = bool(town and observed_market and town.casefold() == observed_market.casefold())
        if county_match or town_match:
            local_observations.append({
                "crop_name": item.get("commodity"),
                "commodity": item.get("commodity"),
                "market": observed_market,
                "county": observed_county,
                "price": item.get("retail_price"),
                "retail_price": item.get("retail_price"),
                "wholesale_price": item.get("wholesale_price"),
                "currency": "KES",
                "price_unit": item.get("unit") or "Unit not supplied",
                "grade": item.get("grade") or None,
                "supply_volume": item.get("supply_volume"),
                "observed_date": item.get("observed_date"),
                "source": "KAMIS",
            })

    national_signals = ((snapshot.get("signals") or {}).get("commodity_signals") or [])
    national_market = [
        {
            "crop_name": item.get("commodity"),
            "commodity": item.get("commodity"),
            "price": item.get("average_retail_price"),
            "retail_price": item.get("average_retail_price"),
            "wholesale_price": item.get("average_wholesale_price"),
            "currency": "KES",
            "price_unit": item.get("unit") or "Unit not supplied",
            "markets_covered": item.get("markets_covered"),
            "counties_covered": item.get("counties_covered"),
            "observed_date": item.get("latest_observation_date"),
            "source": "KAMIS",
        }
        for item in national_signals
        if isinstance(item, dict)
    ]

    return serialise({
        "farm_id": str(farm["_id"]),
        "county": county,
        "town": town,
        "market": local_observations,
        "national_market": national_market,
        "available": bool(local_observations),
        "national_available": bool(national_market),
        "source": "Kenya Agricultural Market Information System (KAMIS)",
        "source_status": kamis_source.get("status", "unavailable"),
        "source_freshness": kamis_source.get("freshness"),
        "source_url": kamis_source.get("source_url") or "https://kamis.kilimo.go.ke/site/market",
        "source_updated_at": kamis_source.get("fetched_at") or snapshot.get("generated_at"),
        "latest_observation_date": kamis_source.get("latest_observation_date"),
        "last_synced": snapshot.get("generated_at"),
        "message": (
            "Verified KAMIS observations loaded."
            if local_observations or national_market
            else "KAMIS market observations are currently unavailable. No estimated or sample prices are being shown."
        ),
    })

# ============================================================
# FARM HEALTH SCORING
# ============================================================

def _soil_score(
    farm: dict,
) -> int:
    explicit = farm.get("soil_score")

    if explicit is not None:
        return max(
            0,
            min(
                100,
                _safe_int(explicit, 50),
            ),
        )

    fertility = str(
        farm.get("soil_fertility", "")
    ).lower()

    if fertility in {
        "excellent",
        "very_high",
    }:
        return 90

    if fertility in {
        "good",
        "high",
    }:
        return 75

    if fertility in {
        "poor",
        "low",
    }:
        return 35

    if farm.get("soil_type"):
        return 65

    return 50


def _water_score(
    farm: dict,
) -> int:
    explicit = farm.get("water_score")

    if explicit is not None:
        return max(
            0,
            min(
                100,
                _safe_int(explicit, 50),
            ),
        )

    irrigation = bool(
        farm.get("irrigation")
        or farm.get("irrigation_available")
    )

    water_source = bool(
        farm.get("water_source")
    )

    reliability = str(
        farm.get("water_reliability", "")
    ).lower()

    if irrigation and reliability in {
        "excellent",
        "reliable",
        "high",
    }:
        return 95

    if irrigation and water_source:
        return 85

    if water_source:
        return 65

    if irrigation:
        return 70

    return 35


def _crop_health_score(
    crops: list[dict],
) -> int:
    if not crops:
        return 50

    values = []

    mapping = {
        "excellent": 95,
        "healthy": 85,
        "good": 80,
        "moderate": 60,
        "stressed": 40,
        "poor": 30,
        "critical": 15,
        "diseased": 20,
    }

    for crop in crops:
        explicit = crop.get("health_score")

        if explicit is not None:
            values.append(
                max(
                    0,
                    min(
                        100,
                        _safe_int(
                            explicit,
                            50,
                        ),
                    ),
                )
            )
            continue

        status = str(
            crop.get("health_status", "")
        ).lower()

        values.append(
            mapping.get(status, 65)
        )

    return round(sum(values) / len(values))


def _productivity_score(
    farm: dict,
    crops: list[dict],
) -> int:
    explicit = farm.get("productivity_score")

    if explicit is not None:
        return max(
            0,
            min(
                100,
                _safe_int(explicit, 50),
            ),
        )

    performances = []

    for crop in crops:
        expected = _safe_float(
            crop.get("expected_yield")
        )

        actual = _safe_float(
            crop.get("actual_yield")
        )

        if expected > 0:
            performances.append(
                max(
                    0,
                    min(
                        100,
                        (actual / expected) * 100,
                    ),
                )
            )

    if performances:
        return round(
            sum(performances)
            / len(performances)
        )

    return 50


def _financial_score(
    farm: dict,
    crops: list[dict],
) -> int:
    explicit = farm.get("financial_score")

    if explicit is not None:
        return max(
            0,
            min(
                100,
                _safe_int(explicit, 50),
            ),
        )

    total_cost = 0.0
    total_revenue = 0.0

    for crop in crops:
        total_cost += _safe_float(
            crop.get("actual_cost")
            or crop.get("estimated_cost")
        )

        total_revenue += _safe_float(
            crop.get("actual_revenue")
            or crop.get("expected_revenue")
        )

    if total_revenue <= 0:
        return 50

    margin = (
        (total_revenue - total_cost)
        / total_revenue
    ) * 100

    return max(
        0,
        min(
            100,
            round(50 + margin),
        ),
    )


def _risk_score(
    farm: dict,
    crops: list[dict],
) -> int:
    explicit = farm.get("risk_score")

    if explicit is not None:
        return max(
            0,
            min(
                100,
                _safe_int(explicit, 50),
            ),
        )

    if not crops:
        return 20

    risks = []

    for crop in crops:
        analysis = calculate_crop_risk(
            pest_risk=crop.get(
                "pest_risk",
                0,
            ),
            disease_risk=crop.get(
                "disease_risk",
                0,
            ),
            water_stress=crop.get(
                "water_stress",
                0,
            ),
            weather_risk=crop.get(
                "weather_risk",
                0,
            ),
            market_risk=crop.get(
                "market_risk",
                0,
            ),
        )

        risks.append(
            analysis["score"]
        )

    return round(
        sum(risks) / len(risks)
    )


# ============================================================
# CROP INTELLIGENCE
# ============================================================

def analyze_crop(
    user_id: str,
    farm_id: str,
    crop_id: str,
) -> dict:
    crop = _collection(CROPS).find_one(
        _crop_filter(
            user_id,
            farm_id,
            crop_id,
        )
    )

    if not crop:
        raise APIError(
            "Crop not found.",
            404,
            "crop_not_found",
        )

    risk = calculate_crop_risk(
        pest_risk=crop.get(
            "pest_risk",
            0,
        ),
        disease_risk=crop.get(
            "disease_risk",
            0,
        ),
        water_stress=crop.get(
            "water_stress",
            0,
        ),
        weather_risk=crop.get(
            "weather_risk",
            0,
        ),
        market_risk=crop.get(
            "market_risk",
            0,
        ),
    )

    yield_analysis = calculate_yield_analysis(
        expected_yield=crop.get(
            "expected_yield",
            0,
        ),
        actual_yield=crop.get(
            "actual_yield",
            0,
        ),
        area=crop.get(
            "area",
            0,
        ),
        area_unit=crop.get(
            "area_unit",
            "acres",
        ),
        yield_unit=crop.get(
            "expected_yield_unit",
            "kg",
        ),
    )

    financials = calculate_crop_financials(
        estimated_cost=crop.get(
            "estimated_cost",
            0,
        ),
        actual_cost=crop.get(
            "actual_cost",
            0,
        ),
        expected_revenue=crop.get(
            "expected_revenue",
            0,
        ),
        actual_revenue=crop.get(
            "actual_revenue",
            0,
        ),
        currency=crop.get(
            "currency",
            "KES",
        ),
    )

    return serialise({
        "crop": crop,
        "risk": risk,
        "yield": yield_analysis,
        "financials": financials,
        "generated_at": now_utc(),
    })


# ============================================================
# FARM INSIGHTS
# ============================================================

def _generate_farm_recommendations(
    *,
    user_id: str,
    farm: dict,
    crops: list[dict],
    health: dict,
) -> list[dict]:
    farm_id = clean_id(farm["_id"])

    recommendations = []

    if health["components"]["water"] < 50:
        recommendations.append(
            recommendation_document(
                owner_user_id=str(user_id),
                farm_id=farm_id,
                title="Improve water security",
                recommendation=(
                    "Your farm currently has limited water "
                    "security. Assess reliable water sources "
                    "and consider irrigation where practical."
                ),
                category="water",
                priority="high",
                confidence=88,
                source="shamba_intelligence",
            )
        )

    if health["components"]["soil"] < 50:
        recommendations.append(
            recommendation_document(
                owner_user_id=str(user_id),
                farm_id=farm_id,
                title="Improve soil management",
                recommendation=(
                    "Your soil profile indicates that soil "
                    "management deserves attention. Consider "
                    "soil testing and an appropriate fertility plan."
                ),
                category="soil",
                priority="high",
                confidence=82,
                source="shamba_intelligence",
            )
        )

    if not crops:
        recommendations.append(
            recommendation_document(
                owner_user_id=str(user_id),
                farm_id=farm_id,
                title="Add your first crop",
                recommendation=(
                    "Add the crops currently growing on this farm "
                    "so Shamba can calculate yield, risk, financial "
                    "and seasonal intelligence."
                ),
                category="farm_setup",
                priority="normal",
                confidence=98,
                source="shamba_intelligence",
            )
        )

    for crop in crops:
        risk = calculate_crop_risk(
            pest_risk=crop.get(
                "pest_risk",
                0,
            ),
            disease_risk=crop.get(
                "disease_risk",
                0,
            ),
            water_stress=crop.get(
                "water_stress",
                0,
            ),
            weather_risk=crop.get(
                "weather_risk",
                0,
            ),
            market_risk=crop.get(
                "market_risk",
                0,
            ),
        )

        if risk["score"] >= 60:
            recommendations.append(
                recommendation_document(
                    owner_user_id=str(user_id),
                    farm_id=farm_id,
                    crop_id=clean_id(
                        crop["_id"]
                    ),
                    title=(
                        f"Review {crop.get('name', 'crop')} risk"
                    ),
                    recommendation=(
                        f"{crop.get('name', 'This crop')} "
                        f"currently has a {risk['level']} risk "
                        "profile. Review water, pest, disease, "
                        "weather and market conditions before "
                        "the next major farm decision."
                    ),
                    category="crop_risk",
                    priority=(
                        "high"
                        if risk["score"] >= 80
                        else "normal"
                    ),
                    confidence=85,
                    source="crop_intelligence",
                )
            )

        expected = _safe_float(
            crop.get("expected_yield")
        )
        actual = _safe_float(
            crop.get("actual_yield")
        )

        if expected > 0 and actual > 0:
            performance = (
                actual / expected
            ) * 100

            if performance < 70:
                recommendations.append(
                    recommendation_document(
                        owner_user_id=str(user_id),
                        farm_id=farm_id,
                        crop_id=clean_id(
                            crop["_id"]
                        ),
                        title=(
                            f"Investigate {crop.get('name', 'crop')} yield"
                        ),
                        recommendation=(
                            f"{crop.get('name', 'This crop')} "
                            f"is currently performing at "
                            f"{performance:.0f}% of expected yield. "
                            "Review planting conditions, nutrition, "
                            "water availability, pests and disease."
                        ),
                        category="yield",
                        priority="high",
                        confidence=90,
                        source="yield_analysis",
                    )
                )

    return recommendations


def _generate_farm_alerts(
    *,
    user_id: str,
    farm: dict,
    crops: list[dict],
    health: dict,
) -> list[dict]:
    farm_id = clean_id(farm["_id"])

    alerts = []

    if health["score"] < 40:
        alerts.append(
            alert_document(
                owner_user_id=str(user_id),
                farm_id=farm_id,
                title="Farm health requires attention",
                message=(
                    "The current farm health score is low. "
                    "Review soil, water, crop health, "
                    "productivity and financial indicators."
                ),
                alert_type="farm_health",
                severity="critical",
                action="Open Farm Health",
                source="shamba_intelligence",
            )
        )

    elif health["score"] < 60:
        alerts.append(
            alert_document(
                owner_user_id=str(user_id),
                farm_id=farm_id,
                title="Farm health needs monitoring",
                message=(
                    "Your farm health is moderate. "
                    "Review the recommended actions before "
                    "the situation becomes more serious."
                ),
                alert_type="farm_health",
                severity="warning",
                action="Review recommendations",
                source="shamba_intelligence",
            )
        )

    for crop in crops:
        risk = calculate_crop_risk(
            pest_risk=crop.get(
                "pest_risk",
                0,
            ),
            disease_risk=crop.get(
                "disease_risk",
                0,
            ),
            water_stress=crop.get(
                "water_stress",
                0,
            ),
            weather_risk=crop.get(
                "weather_risk",
                0,
            ),
            market_risk=crop.get(
                "market_risk",
                0,
            ),
        )

        if risk["score"] >= 80:
            alerts.append(
                alert_document(
                    owner_user_id=str(user_id),
                    farm_id=farm_id,
                    crop_id=clean_id(
                        crop["_id"]
                    ),
                    title=(
                        f"Critical crop risk: "
                        f"{crop.get('name', 'Crop')}"
                    ),
                    message=(
                        f"{crop.get('name', 'This crop')} "
                        "has reached a critical risk level. "
                        "Immediate assessment is recommended."
                    ),
                    alert_type="crop_risk",
                    severity="critical",
                    action="Analyze crop",
                    source="crop_intelligence",
                )
            )

    return alerts


def _replace_generated_recommendations(
    user_id: str,
    farm_id: str,
    documents: list[dict],
) -> None:
    """
    Replace only automatically generated recommendations.

    Manual/user-created recommendations remain untouched.
    """

    query = {
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "source": {
            "$in": [
                "shamba_intelligence",
                "crop_intelligence",
                "yield_analysis",
                "farm_profile",
            ]
        },
        "status": "active",
    }

    _collection(RECOMMENDATIONS).update_many(
        query,
        {
            "$set": {
                "status": "replaced",
                "updated_at": now_utc(),
            }
        },
    )

    if documents:
        _collection(RECOMMENDATIONS).insert_many(
            documents
        )


def _replace_generated_alerts(
    user_id: str,
    farm_id: str,
    documents: list[dict],
) -> None:
    query = {
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "source": {
            "$in": [
                "shamba_intelligence",
                "crop_intelligence",
            ]
        },
        "status": "active",
    }

    _collection(ALERTS).update_many(
        query,
        {
            "$set": {
                "status": "replaced",
                "updated_at": now_utc(),
            }
        },
    )

    if documents:
        _collection(ALERTS).insert_many(
            documents
        )


def generate_farm_insight(
    user_id: str,
    farm_id: str,
    *,
    persist: bool = True,
) -> dict:
    """
    Generate the current farm intelligence snapshot.

    This function is the central Shamba intelligence engine.
    """

    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    farm_id_string = clean_id(
        farm["_id"]
    )

    crops_raw = list(
        _collection(CROPS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
    )

    activities_raw = list(
        _collection(ACTIVITIES)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
        .sort(
            "activity_date",
            -1,
        )
        .limit(50)
    )

    harvests_raw = list(
        _collection(HARVESTS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
        .sort(
            "harvest_date",
            -1,
        )
    )

    crops = serialise_many(crops_raw)
    activities = serialise_many(
        activities_raw
    )
    harvests = serialise_many(
        harvests_raw
    )

    soil_score = _soil_score(farm)
    water_score = _water_score(farm)
    crop_score = _crop_health_score(crops)
    productivity_score = _productivity_score(
        farm,
        crops,
    )
    financial_score = _financial_score(
        farm,
        crops,
    )
    risk_score = _risk_score(
        farm,
        crops,
    )

    health = calculate_farm_health(
        soil_score=soil_score,
        water_score=water_score,
        crop_score=crop_score,
        productivity_score=productivity_score,
        financial_score=financial_score,
        risk_score=risk_score,
    )

    recommendations = _generate_farm_recommendations(
        user_id=str(user_id),
        farm=farm,
        crops=crops_raw,
        health=health,
    )

    alerts = _generate_farm_alerts(
        user_id=str(user_id),
        farm=farm,
        crops=crops_raw,
        health=health,
    )

    recommendation_text = [
        item.get(
            "recommendation",
            "",
        )
        for item in recommendations
    ]

    risk_text = [
        item.get(
            "message",
            "",
        )
        for item in alerts
    ]

    strengths = []

    if soil_score >= 70:
        strengths.append(
            "Soil conditions are currently favorable."
        )

    if water_score >= 70:
        strengths.append(
            "Water availability is relatively strong."
        )

    if crop_score >= 70:
        strengths.append(
            "Current crop health is generally good."
        )

    if productivity_score >= 70:
        strengths.append(
            "Farm productivity is performing well."
        )

    if financial_score >= 70:
        strengths.append(
            "The farm has a positive financial outlook."
        )

    summary = (
        f"Farm health is {health['score']}/100 "
        f"({health['status']}). "
        f"Productivity is {productivity_score}/100 "
        f"and current operational risk is "
        f"{risk_score}/100."
    )

    insight_document = farm_insight_document(
        owner_user_id=str(user_id),
        farm_id=farm_id_string,
        health_score=health["score"],
        productivity_score=productivity_score,
        risk_score=risk_score,
        soil_score=soil_score,
        water_score=water_score,
        crop_score=crop_score,
        financial_score=financial_score,
        summary=summary,
        strengths=strengths,
        risks=risk_text,
        recommendations=recommendation_text,
        ai_summary="",
        model="",
    )

    if persist:
        _collection(INSIGHTS).update_one(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
                "status": "active",
            },
            {
                "$set": insight_document,
            },
            upsert=True,
        )

        _replace_generated_recommendations(
            str(user_id),
            farm_id_string,
            recommendations,
        )

        _replace_generated_alerts(
            str(user_id),
            farm_id_string,
            alerts,
        )

        _collection(FARMS).update_one(
            {
                "_id": farm["_id"],
            },
            {
                "$set": {
                    "health_score": health["score"],
                    "productivity_score": productivity_score,
                    "risk_level": health["status"],
                    "last_ai_analysis": now_utc(),
                    "updated_at": now_utc(),
                }
            },
        )

    return serialise({
        "farm": farm,
        "health": health,
        "insight": insight_document,
        "recommendations": recommendations,
        "alerts": alerts,
        "generated_at": now_utc(),
    })


# ============================================================
# STORED INSIGHT
# ============================================================

def get_latest_insight(
    user_id: str,
    farm_id: str,
) -> dict | None:
    insight = _collection(INSIGHTS).find_one(
        {
            "owner_user_id": str(user_id),
            "farm_id": str(farm_id),
            "status": "active",
        },
        sort=[
            ("updated_at", -1),
            ("generated_at", -1),
        ],
    )

    return serialise(insight)


# ============================================================
# RECOMMENDATIONS
# ============================================================

def list_recommendations(
    user_id: str,
    farm_id: str,
) -> list[dict]:
    recommendations = list(
        _collection(RECOMMENDATIONS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": str(farm_id),
                "status": "active",
            }
        )
        .sort(
            [
                ("priority", -1),
                ("created_at", -1),
            ]
        )
    )

    return serialise_many(
        recommendations
    )


def create_recommendation(
    user_id: str,
    farm_id: str,
    *,
    title: str,
    recommendation: str,
    category: str = "general",
    priority: str = "normal",
    confidence: Any = 50,
    crop_id: str | None = None,
) -> dict:
    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    document = recommendation_document(
        owner_user_id=str(user_id),
        farm_id=str(farm_id),
        title=title,
        recommendation=recommendation,
        category=category,
        priority=priority,
        confidence=confidence,
        source="manual",
        crop_id=crop_id,
    )

    result = _collection(
        RECOMMENDATIONS
    ).insert_one(document)

    created_document = (
        _collection(RECOMMENDATIONS).find_one(
            {
                "_id": result.inserted_id,
            }
        )
    )

    return serialise(
        created_document
    )


# ============================================================
# ALERTS
# ============================================================

def list_alerts(
    user_id: str,
    farm_id: str,
) -> list[dict]:
    alerts = list(
        _collection(ALERTS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": str(farm_id),
                "status": "active",
            }
        )
        .sort(
            [
                ("read", 1),
                ("created_at", -1),
            ]
        )
    )

    return serialise_many(alerts)


def mark_alert_read(
    user_id: str,
    farm_id: str,
    alert_id: str,
) -> dict:
    result = _collection(
        ALERTS
    ).find_one_and_update(
        {
            "owner_user_id": str(user_id),
            "farm_id": str(farm_id),
            "_id": object_id(alert_id),
        },
        {
            "$set": {
                "read": True,
                "updated_at": now_utc(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )

    if not result:
        raise APIError(
            "Alert not found.",
            404,
            "alert_not_found",
        )

    return serialise(result)


# ============================================================
# AI CONTEXT
# ============================================================

def get_ai_context(
    user_id: str,
    farm_id: str,
) -> dict:
    """
    Build structured Shamba context for RevelaAI.

    No raw LTM text is generated here.
    """

    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    farmer = _collection(FARMERS).find_one(
        {
            "owner_user_id": str(user_id),
            "status": {"$ne": "deleted"},
        }
    )

    farm_id_string = clean_id(
        farm["_id"]
    )

    crops = serialise_many(
        list(
            _collection(CROPS).find(
                {
                    "owner_user_id": str(user_id),
                    "farm_id": farm_id_string,
                }
            )
        )
    )

    activities = serialise_many(
        list(
            _collection(ACTIVITIES)
            .find(
                {
                    "owner_user_id": str(user_id),
                    "farm_id": farm_id_string,
                }
            )
            .sort(
                "activity_date",
                -1,
            )
            .limit(50)
        )
    )

    harvests = serialise_many(
        list(
            _collection(HARVESTS)
            .find(
                {
                    "owner_user_id": str(user_id),
                    "farm_id": farm_id_string,
                }
            )
            .sort(
                "harvest_date",
                -1,
            )
        )
    )

    insight = get_latest_insight(
        str(user_id),
        farm_id_string,
    )

    if not insight:
        generated = generate_farm_insight(
            str(user_id),
            farm_id_string,
            persist=True,
        )

        insight = generated.get(
            "insight"
        ) or {}

    weather = _normalise_weather(
        farm
    )

    market = _normalise_market(
        farm
    )

    farmer_context = (
        serialise(farmer)
        if farmer
        else {}
    )

    farm_context = dict(farm)
    farm_context["_id"] = farm_id_string

    return build_ai_farm_context(
        farmer=farmer_context,
        farm=farm_context,
        crops=crops,
        activities=activities,
        harvests=harvests,
        weather=weather
        if _weather_available(weather)
        else {},
        market=market,
        insights=insight or {},
    )


# ============================================================
# FARM COMMAND CENTER
# ============================================================

def farm_command_center(
    user_id: str,
    farm_id: str,
) -> dict:
    """
    Full Farm Operating System command-center payload.
    """

    farm = _collection(FARMS).find_one(
        _farm_filter(user_id, farm_id)
    )

    if not farm:
        raise APIError(
            "Farm not found.",
            404,
            "farm_not_found",
        )

    farm_id_string = clean_id(
        farm["_id"]
    )

    crops_raw = list(
        _collection(CROPS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
    )

    activities_raw = list(
        _collection(ACTIVITIES)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
        .sort(
            "activity_date",
            -1,
        )
        .limit(20)
    )

    harvests_raw = list(
        _collection(HARVESTS)
        .find(
            {
                "owner_user_id": str(user_id),
                "farm_id": farm_id_string,
            }
        )
        .sort(
            "harvest_date",
            -1,
        )
    )

    insight = get_latest_insight(
        str(user_id),
        farm_id_string,
    )

    if not insight:
        generated = generate_farm_insight(
            str(user_id),
            farm_id_string,
            persist=True,
        )

        insight = generated.get(
            "insight"
        ) or {}

    crops = serialise_many(
        crops_raw
    )

    activities = serialise_many(
        activities_raw
    )

    harvests = serialise_many(
        harvests_raw
    )

    summary = build_dashboard_summary(
        farm=farm,
        crops=crops,
        activities=activities,
        harvests=harvests,
        insight=insight,
    )

    weather = _normalise_weather(
        farm
    )

    market = _normalise_market(
        farm
    )

    recommendations = list_recommendations(
        str(user_id),
        farm_id_string,
    )

    alerts = list_alerts(
        str(user_id),
        farm_id_string,
    )

    return serialise({
        "summary": summary,
        "farm": farm,
        "health": {
            "score": insight.get("health_score"),
            "status": insight.get("health_status"),
            "risk_level": insight.get("risk_level"),
            "components": insight.get(
                "health_components",
                {},
            ),
        },
        "weather": (
            weather
            if _weather_available(weather)
            else None
        ),
        "market": market,
        "crops": crops,
        "recent_activities": activities,
        "harvests": harvests,
        "recommendations": recommendations,
        "alerts": alerts,
        "location": {
            "latitude": farm.get("latitude"),
            "longitude": farm.get("longitude"),
            "accuracy": farm.get("location_accuracy"),
            "source": farm.get("location_source"),
            "county": farm.get("county", ""),
            "town": farm.get("town", ""),
            "location": farm.get("location", ""),
        },
        "generated_at": now_utc(),
    })


# ============================================================
# DASHBOARD
# ============================================================

def dashboard(
    user_id: str,
) -> dict:
    """
    Main Shamba dashboard.

    If the farmer has farms, the first active farm becomes
    the primary farm while all farms remain available.
    """

    farms = list_farms(
        str(user_id)
    )

    farmer = get_farmer(
        str(user_id)
    )

    if not farms:
        return serialise({
            "farmer": farmer,
            "farms": [],
            "primary_farm": None,
            "summary": {
                "farm_count": 0,
                "crop_count": 0,
                "active_crop_count": 0,
                "harvest_count": 0,
                "health_score": None,
            },
            "needs_setup": True,
            "generated_at": now_utc(),
        })

    # The dashboard route requires at least one farm whose rights have
    # been reviewed. Never anchor the command center to a newer unreviewed
    # farm merely because it appears first in the creation-date ordering.
    verified_farms = [
        farm for farm in farms
        if str(farm.get("legal_verification_status") or "").strip().lower() == "verified"
    ]
    if not verified_farms:
        return serialise({
            "farmer": farmer,
            "farms": farms,
            "primary_farm": None,
            "summary": {
                "farm_count": len(farms),
                "crop_count": 0,
                "active_crop_count": 0,
                "harvest_count": 0,
                "health_score": None,
            },
            "needs_setup": True,
            "verification_required": True,
            "generated_at": now_utc(),
        })

    primary = verified_farms[0]

    primary_id = primary.get(
        "id"
    )

    command_center = farm_command_center(
        str(user_id),
        primary_id,
    )

    total_crops = _collection(
        CROPS
    ).count_documents(
        {
            "owner_user_id": str(user_id),
        }
    )

    active_crops = _collection(
        CROPS
    ).count_documents(
        {
            "owner_user_id": str(user_id),
            "status": {
                "$nin": [
                    "harvested",
                    "completed",
                    "cancelled",
                ]
            },
        }
    )

    harvest_count = _collection(
        HARVESTS
    ).count_documents(
        {
            "owner_user_id": str(user_id),
        }
    )

    return serialise({
        "farmer": farmer,
        "farms": farms,
        "primary_farm": command_center,
        "summary": {
            "farm_count": len(farms),
            "crop_count": total_crops,
            "active_crop_count": active_crops,
            "harvest_count": harvest_count,
            "health_score": command_center[
                "health"
            ].get("score"),
            "health_status": command_center[
                "health"
            ].get("status"),
            "risk_level": command_center[
                "health"
            ].get("risk_level"),
        },
        "needs_setup": False,
        "generated_at": now_utc(),
    })


# ============================================================
# REFRESH INTELLIGENCE
# ============================================================

def refresh_farm_intelligence(
    user_id: str,
    farm_id: str,
) -> dict:
    """
    Explicit intelligence refresh endpoint.

    This is useful after:
      - adding a crop
      - updating soil/water data
      - syncing weather
      - syncing market prices
      - completing farm activities
    """

    result = generate_farm_insight(
        str(user_id),
        str(farm_id),
        persist=True,
    )

    log_action(
        user_id,
        "shamba_intelligence_refreshed",
        {
            "farm_id": str(farm_id),
        },
    )

    return result


# ============================================================
# FARM RECOMMENDATIONS SNAPSHOT
# ============================================================

def recommendations_snapshot(
    user_id: str,
    farm_id: str,
) -> dict:
    insight = get_latest_insight(
        str(user_id),
        str(farm_id),
    )

    if not insight:
        insight_result = generate_farm_insight(
            str(user_id),
            str(farm_id),
            persist=True,
        )

        insight = (
            insight_result.get(
                "insight"
            )
            or {}
        )

    return serialise({
        "farm_id": str(farm_id),
        "recommendations": list_recommendations(
            str(user_id),
            str(farm_id),
        ),
        "insight": insight,
        "updated_at": now_utc(),
    })


# ============================================================
# FARM ALERT SNAPSHOT
# ============================================================

def alerts_snapshot(
    user_id: str,
    farm_id: str,
) -> dict:
    return serialise({
        "farm_id": str(farm_id),
        "alerts": list_alerts(
            str(user_id),
            str(farm_id),
        ),
        "unread_count": _collection(
            ALERTS
        ).count_documents(
            {
                "owner_user_id": str(user_id),
                "farm_id": str(farm_id),
                "status": "active",
                "read": False,
            }
        ),
        "updated_at": now_utc(),
    })


# ============================================================
# SOIL pH TEST HISTORY
# ============================================================

def list_soil_tests(user_id: str, farm_id: str) -> list[dict]:
    """Return pH test records for a farm owned by the authenticated user."""
    farm = _collection(FARMS).find_one(_farm_filter(user_id, farm_id))
    if not farm:
        raise APIError("Farm not found.", 404, "farm_not_found")

    records = list(
        _collection(SOIL_TESTS)
        .find({
            "owner_user_id": str(user_id),
            "farm_id": str(farm_id),
        })
        .sort("created_at", -1)
        .limit(50)
    )
    return serialise_many(records)


def create_soil_test(user_id: str, farm_id: str, payload: dict) -> dict:
    """Persist a soil pH test. Only measured readings update the farm's soil_ph field."""
    farm = _collection(FARMS).find_one(_farm_filter(user_id, farm_id))
    if not farm:
        raise APIError("Farm not found.", 404, "farm_not_found")

    now = now_utc()
    measured_ph = payload.get("measured_ph")
    method = payload.get("method", "")
    calibration_status = payload.get("calibration_status", "not_applicable")
    trusted_numeric_reading = (
        measured_ph is not None
        and (method != "digital_meter" or calibration_status == "calibrated")
    )
    measurement_status = (
        "measured" if trusted_numeric_reading
        else "uncalibrated_reading" if measured_ph is not None
        else "visual_estimate_only"
    )
    document = {
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "method": method,
        "measured_ph": measured_ph,
        "measurement_status": measurement_status,
        "calibration_status": calibration_status,
        "calibration_date": payload.get("calibration_date", ""),
        "kit_name": payload.get("kit_name", ""),
        "sample_depth_cm": payload.get("sample_depth_cm"),
        "sample_location": payload.get("sample_location", ""),
        "ai_visual_estimate": payload.get("ai_visual_estimate", ""),
        "ai_assessment": payload.get("ai_assessment", ""),
        "notes": payload.get("notes", ""),
        "created_at": now,
        "updated_at": now,
    }
    result = _collection(SOIL_TESTS).insert_one(document)
    saved = _collection(SOIL_TESTS).find_one({"_id": result.inserted_id})

    # A visually inferred estimate is never allowed to overwrite the farm's measured pH.
    if trusted_numeric_reading:
        _collection(FARMS).update_one(
            _farm_filter(user_id, farm_id),
            {"$set": {
                "soil_ph": measured_ph,
                "soil_ph_method": document["method"],
                "soil_ph_calibration_status": document["calibration_status"],
                "soil_ph_tested_at": now,
                "updated_at": now,
            }},
        )

    log_action(user_id, "shamba_soil_ph_test_recorded", {
        "farm_id": str(farm_id),
        "soil_test_id": clean_id(result.inserted_id),
        "measurement_status": document["measurement_status"],
        "method": document["method"],
    })
    return serialise(saved)


# ============================================================
# CROP JOURNEY RECORDS FOR REVELAAI CONTEXT
# ============================================================

def list_crop_journey_records(user_id: str, farm_id: str, crop_id: str | None = None) -> list[dict]:
    """Return only the authenticated owner's crop-stage observations."""
    get_farm(user_id, farm_id)
    query = {"owner_user_id": str(user_id), "farm_id": str(farm_id)}
    if crop_id:
        query["crop_id"] = str(crop_id)
    records = list(_collection("jumuiya_shamba_crop_journey").find(query).sort("recorded_at", -1).limit(100))
    return serialise_many(records)


def list_crop_journey_tasks(user_id: str, farm_id: str, crop_id: str | None = None) -> list[dict]:
    """Return only the authenticated owner's crop tasks."""
    get_farm(user_id, farm_id)
    query = {"owner_user_id": str(user_id), "farm_id": str(farm_id)}
    if crop_id:
        query["crop_id"] = str(crop_id)
    records = list(_collection("jumuiya_shamba_crop_tasks").find(query).sort("created_at", -1).limit(100))
    return serialise_many(records)
