"""Shamba Farmer OS operational records.

These collections are farm-scoped and owner-scoped. Existing crop, harvest,
weather, trust and marketplace records remain the source of truth for those
domains; this module adds the missing plot, livestock, task and farm-ledger
primitives without duplicating them.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import math
import logging
from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request

from backend.jumuiya.core.permissions import require_authenticated, current_user_id
from backend.jumuiya.core.responses import ok, created
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.database import collection
from backend.jumuiya.shamba import services
from backend.jumuiya.shamba.trust_routes import ensure_farm_verified

shamba_operations_bp = Blueprint("jumuiya_shamba_operations", __name__, url_prefix="/operations")
logger = logging.getLogger(__name__)

PLOTS = "jumuiya_shamba_plots"
LIVESTOCK = "jumuiya_shamba_livestock"
LIVESTOCK_PRODUCTION = "jumuiya_shamba_livestock_production"
ANIMALS = "jumuiya_shamba_animals"
VETERINARY = "jumuiya_shamba_veterinary_records"
REPRODUCTION = "jumuiya_shamba_animal_reproduction"
TASKS = "jumuiya_shamba_operations_tasks"
LEDGER = "jumuiya_shamba_ledger"
TASK_STATES = {"pending", "in_progress", "completed", "cancelled"}
LIVESTOCK_TYPES = {"dairy", "poultry", "goats", "sheep", "pigs", "fish", "bees", "other"}


def _now():
    return datetime.now(timezone.utc)


def _farm(user_id, farm_id):
    # All operational data remains behind the same reviewed-farm-rights gate
    # used by crop, soil-test and farm-activity writes.
    return services.serialise(ensure_farm_verified(str(user_id), str(farm_id)))


def _body():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise APIError("A JSON object is required.", 400, "invalid_json")
    return value


def _text(data, key, required=False, limit=180):
    value = data.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise APIError(f"{key} must be text.", 422, "validation_error")
    value = value.strip()
    if required and not value:
        raise APIError(f"{key} is required.", 422, "validation_error")
    if len(value) > limit:
        raise APIError(f"{key} is too long.", 422, "validation_error")
    return value


def _number(data, key, required=False, minimum=0, maximum=None):
    value = data.get(key)
    if value in (None, "") and not required:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise APIError(f"{key} must be numeric.", 422, "validation_error")
    if not math.isfinite(number):
        raise APIError(f"{key} must be a finite number.", 422, "validation_error")
    if minimum is not None and number < minimum:
        raise APIError(f"{key} must be at least {minimum}.", 422, "validation_error")
    if maximum is not None and number > maximum:
        raise APIError(f"{key} must be at most {maximum}.", 422, "validation_error")
    return number


def _list(name, user_id, farm_id, limit=300):
    return services.serialise_many(list(collection(name).find({
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "status": {"$ne": "deleted"}
    }).sort("created_at", -1).limit(limit)))


@shamba_operations_bp.get("/farms/<farm_id>/overview")
@require_authenticated
def operations_overview(farm_id):
    user_id = str(current_user_id())
    farm = _farm(user_id, farm_id)
    plots = _list(PLOTS, user_id, farm_id)
    livestock = _list(LIVESTOCK, user_id, farm_id)
    animals = _list(ANIMALS, user_id, farm_id, 1000)
    tasks = _list(TASKS, user_id, farm_id)
    ledger = _list(LEDGER, user_id, farm_id, 500)
    crops = services.list_crops(user_id, farm_id)
    production = _list(LIVESTOCK_PRODUCTION, user_id, farm_id, 200)
    veterinary = _list(VETERINARY, user_id, farm_id, 500)
    reproduction = _list(REPRODUCTION, user_id, farm_id, 1000)
    now = datetime.now(timezone.utc)
    veterinary_due = []
    for record in veterinary:
        due_at = record.get("next_due_at")
        if due_at is None:
            continue
        due_status = _veterinary_due_status(due_at, now)
        if due_status is None:
            continue
        veterinary_due.append({**record, "due_status": due_status})
    veterinary_due.sort(key=lambda item: item.get("next_due_at") or now)
    livestock_performance = list(collection(LIVESTOCK_PRODUCTION).aggregate([
        {"$match": {"owner_user_id": str(user_id), "farm_id": str(farm_id)}},
        {"$group": {
            "_id": {"category": "$livestock_category", "group_id": "$group_id", "group_name": "$group_name", "record_type": "$record_type", "unit": "$unit"},
            "record_count": {"$sum": 1},
            "total_quantity": {"$sum": {"$ifNull": ["$quantity", 0]}},
            "total_cost": {"$sum": {"$ifNull": ["$cost", 0]}},
            "latest_recorded_at": {"$max": "$recorded_at"},
        }},
        {"$sort": {"_id.category": 1, "_id.group_name": 1, "_id.record_type": 1}},
    ]))
    livestock_performance = [{
        "category": item.get("_id", {}).get("category"),
        "group_id": str(item.get("_id", {}).get("group_id")) if item.get("_id", {}).get("group_id") is not None else None,
        "group_name": item.get("_id", {}).get("group_name"),
        "record_type": item.get("_id", {}).get("record_type"),
        "unit": item.get("_id", {}).get("unit"),
        "record_count": int(item.get("record_count") or 0),
        "total_quantity": float(item.get("total_quantity") or 0),
        "total_cost": float(item.get("total_cost") or 0),
        "latest_recorded_at": item.get("latest_recorded_at"),
    } for item in livestock_performance]
    crop_journey = services.serialise_many(list(collection("jumuiya_shamba_crop_journey").find({
        "owner_user_id": user_id, "farm_id": str(farm_id)
    }).sort("recorded_at", -1).limit(500)))
    totals = list(collection(LEDGER).aggregate([
        {"$match": {"owner_user_id": user_id, "farm_id": str(farm_id)}},
        {"$group": {
            "_id": None,
            "income": {"$sum": {"$cond": [{"$eq": ["$entry_type", "income"]}, {"$ifNull": ["$amount", 0]}, 0]}},
            "expenses": {"$sum": {"$cond": [{"$eq": ["$entry_type", "expense"]}, {"$ifNull": ["$amount", 0]}, 0]}},
        }},
    ]))
    income = float((totals[0] if totals else {}).get("income") or 0)
    expenses = float((totals[0] if totals else {}).get("expenses") or 0)
    return ok({
        "farm": farm, "plots": plots, "crops": crops, "livestock": livestock, "animals": animals,
        "production": production, "livestock_performance": livestock_performance,
        "veterinary": veterinary, "veterinary_due": veterinary_due, "reproduction": reproduction,
        "crop_journey": crop_journey, "tasks": tasks,
        "ledger": ledger, "summary": {
            "plot_count": len(plots), "crop_count": len(crops),
            "livestock_groups": len(livestock),
            "open_tasks": sum(x.get("status") in {"pending", "in_progress"} for x in tasks),
            "income": round(income, 2), "expenses": round(expenses, 2),
            "net_cashflow": round(income - expenses, 2),
        }
    })


@shamba_operations_bp.post("/farms/<farm_id>/plots")
@require_authenticated
def create_plot(farm_id):
    document = create_plot_record(str(current_user_id()), farm_id, _body())
    return created(document, "Farm plot created.")


@shamba_operations_bp.post("/farms/<farm_id>/livestock")
@require_authenticated
def create_livestock_group(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    data = _body()
    category = _text(data, "category", True, 30).lower()
    if category not in LIVESTOCK_TYPES:
        raise APIError("Choose a supported livestock category.", 422, "livestock_category_invalid")
    count = _number(data, "count", True, 1)
    if not count.is_integer():
        raise APIError("count must be a whole number of animals.", 422, "livestock_count_invalid")
    now = _now()
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id),
        "name": _text(data, "name", True, 100), "category": category,
        "breed": _text(data, "breed", False, 100), "count": int(count),
        "production_unit": _text(data, "production_unit", False, 40),
        "daily_production": _number(data, "daily_production"),
        "production_notes": _text(data, "production_notes", False, 500),
        "status": "active", "created_at": now, "updated_at": now,
    }
    result = collection(LIVESTOCK).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(user_id, "shamba_livestock_group_created", {"farm_id": str(farm_id), "group_id": str(result.inserted_id)})
    return created(services.serialise(document), "Livestock group created.")


@shamba_operations_bp.post("/farms/<farm_id>/tasks")
@require_authenticated
def create_farm_task(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    data = _body()
    title = _text(data, "title", True, 160)
    due_date = _text(data, "due_date", False, 40)
    if due_date:
        try:
            datetime.fromisoformat(due_date.replace("Z", "+00:00"))
        except ValueError:
            raise APIError("due_date must be an ISO date or timestamp.", 422, "task_due_date_invalid")
    priority = _text(data, "priority") or "normal"
    if priority not in {"low", "normal", "high", "urgent"}:
        raise APIError("Choose a valid task priority.", 422, "task_priority_invalid")
    document = create_farm_task_record(user_id, farm_id, data)
    return created(document, "Farm task created.")


@shamba_operations_bp.patch("/farms/<farm_id>/tasks/<task_id>")
@require_authenticated
def update_farm_task(farm_id, task_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    updated = update_farm_task_record(user_id, farm_id, task_id, _body())
    return ok(updated, "Farm task updated.")


@shamba_operations_bp.post("/farms/<farm_id>/ledger")
@require_authenticated
def create_ledger_entry(farm_id):
    return created(create_farm_ledger_record(str(current_user_id()), farm_id, _body()), "Farm financial entry recorded.")


# ---------------------------------------------------------------------------
# Plot, crop lifecycle, livestock production and veterinary domain services.
# These helpers are shared by HTTP routes and the authenticated offline
# batch dispatcher so online/offline writes use identical validation.
# ---------------------------------------------------------------------------

CROP_LIFECYCLE_STAGES = (
    "land_clearing", "ploughing", "harrowing", "planting", "germination",
    "weeding", "fertilising", "pest_monitoring", "disease_monitoring",
    "flowering", "fruiting", "maturity", "harvesting", "post_harvest",
    "completed", "failed",
)
PRODUCTION_TYPES = {
    "dairy": {"milk", "feed", "weight", "mortality", "birth", "breeding"},
    "poultry": {"eggs", "feed", "weight", "mortality", "hatch", "vaccination"},
}
VETERINARY_TYPES = {"vaccination", "treatment", "checkup", "deworming", "disease", "injury", "breeding", "other"}
REMINDER_OPTIONS = {0, 5, 10, 15, 30, 60, 1440}


def _object_id(value, label):
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid " + label + " identifier.", 400, "invalid_" + label + "_id")


def _veterinary_due_status(due_at, now=None):
    if isinstance(due_at, str):
        try:
            due_at = datetime.fromisoformat(due_at.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(due_at, datetime):
        return None
    if due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if due_at < reference:
        return "overdue"
    if due_at <= reference + timedelta(days=7):
        return "due_soon"
    return "scheduled"


def _parse_when(value, field, required=False):
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise APIError(field + " is required.", 422, "date_required")
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise APIError(field + " must be an ISO date or timestamp.", 422, "date_invalid")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _geojson_boundary(value):
    if value in (None, ""):
        return None
    if not isinstance(value, dict) or value.get("type") not in {"Polygon", "MultiPolygon"}:
        raise APIError("boundary must be a GeoJSON Polygon or MultiPolygon.", 422, "plot_boundary_invalid")
    coordinates = value.get("coordinates")
    polygons = [coordinates] if value.get("type") == "Polygon" else coordinates
    if not isinstance(polygons, list) or not polygons:
        raise APIError("boundary must contain at least one polygon ring.", 422, "plot_boundary_invalid")
    for polygon in polygons:
        if not isinstance(polygon, list) or not polygon:
            raise APIError("Each polygon must contain an exterior ring.", 422, "plot_boundary_invalid")
        for ring in polygon:
            if not isinstance(ring, list) or len(ring) < 4:
                raise APIError("Each boundary ring must contain at least four coordinates.", 422, "plot_boundary_invalid")
            points = []
            for point in ring:
                if not isinstance(point, (list, tuple)) or len(point) < 2:
                    raise APIError("Boundary coordinates must be [longitude, latitude] pairs.", 422, "plot_boundary_invalid")
                try:
                    longitude, latitude = float(point[0]), float(point[1])
                except (TypeError, ValueError, OverflowError):
                    raise APIError("Boundary coordinates must be numeric.", 422, "plot_boundary_invalid")
                if not math.isfinite(longitude) or not math.isfinite(latitude) or not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
                    raise APIError("Boundary coordinates are outside valid GPS ranges.", 422, "plot_boundary_invalid")
                points.append((longitude, latitude))
            if points[0] != points[-1]:
                raise APIError("GeoJSON boundary rings must be closed.", 422, "plot_boundary_not_closed")
    return {"type": value["type"], "coordinates": coordinates}


def _owned_plot(user_id, farm_id, plot_id):
    plot = collection(PLOTS).find_one({
        "_id": _object_id(plot_id, "plot"),
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "status": {"$ne": "deleted"},
    })
    if not plot:
        raise APIError("Plot not found in this farm.", 404, "plot_not_found")
    return plot


def _owned_livestock(user_id, farm_id, group_id):
    group = collection(LIVESTOCK).find_one({
        "_id": _object_id(group_id, "livestock_group"),
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "status": {"$ne": "deleted"},
    })
    if not group:
        raise APIError("Livestock group not found in this farm.", 404, "livestock_group_not_found")
    return group


def _owned_animal(user_id, farm_id, animal_id):
    animal = collection(ANIMALS).find_one({
        "_id": _object_id(animal_id, "animal"),
        "owner_user_id": str(user_id),
        "farm_id": str(farm_id),
        "status": {"$ne": "deleted"},
    })
    if not animal:
        raise APIError("Animal not found in this farm.", 404, "animal_not_found")
    _owned_livestock(user_id, farm_id, animal.get("group_id"))
    return animal



def _validated_media_urls(value):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > 12:
        raise APIError("photo_urls must be a list containing at most 12 URLs.", 422, "animal_media_invalid")
    urls = []
    for raw in value:
        url = str(raw or "").strip()
        if not (url.startswith("https://") or url.startswith("http://")) or len(url) > 2048:
            raise APIError("Each animal photo must be an HTTP(S) media URL.", 422, "animal_media_invalid")
        urls.append(url)
    return list(dict.fromkeys(urls))


def _validated_attachments(value):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > 20:
        raise APIError("attachments must be a list containing at most 20 items.", 422, "animal_attachment_invalid")
    result = []
    for item in value:
        if not isinstance(item, dict):
            raise APIError("Each attachment must be an object.", 422, "animal_attachment_invalid")
        url = str(item.get("url") or "").strip()
        if not (url.startswith("https://") or url.startswith("http://")) or len(url) > 2048:
            raise APIError("Each attachment requires an HTTP(S) URL.", 422, "animal_attachment_invalid")
        result.append({"url": url, "name": str(item.get("name") or "Attachment")[:160],
                       "kind": str(item.get("kind") or "document")[:40],
                       "content_type": str(item.get("content_type") or "")[:120]})
    return result


def create_livestock_animal_record(user_id, farm_id, group_id, data):
    _farm(user_id, farm_id)
    group = _owned_livestock(user_id, farm_id, group_id)
    tag = _text(data, "animal_tag", False, 80).upper()
    if tag and collection(ANIMALS).find_one({
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "animal_tag": tag,
        "status": {"$ne": "deleted"},
    }):
        raise APIError("That animal tag is already registered on this farm.", 409, "animal_tag_exists")
    sex = _text(data, "sex", False, 12).lower()
    if sex and sex not in {"female", "male", "unknown"}:
        raise APIError("sex must be female, male or unknown.", 422, "animal_sex_invalid")
    birth_date = _text(data, "birth_date", False, 40)
    acquired_on = _text(data, "acquired_on", False, 40)
    for field, value in (("birth_date", birth_date), ("acquired_on", acquired_on)):
        if value:
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                raise APIError(f"{field} must be an ISO date or timestamp.", 422, "animal_date_invalid")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "group_id": str(group_id),
        "animal_tag": tag or f"AN-{ObjectId()}".upper(),
        "name": _text(data, "name", False, 100),
        "species": str(group.get("category") or "other"),
        "breed": _text(data, "breed", False, 100) or str(group.get("breed") or ""),
        "sex": sex or "unknown", "birth_date": birth_date or None,
        "acquired_on": acquired_on or None,
        "source": _text(data, "source", False, 100),
        "weight_kg": _number(data, "weight_kg", False, 0.001),
        "identification_method": _text(data, "identification_method", False, 60),
        "mother_tag": _text(data, "mother_tag", False, 80),
        "father_tag": _text(data, "father_tag", False, 80),
        "notes": _text(data, "notes", False, 1000),
        "description": _text(data, "description", False, 1200),
        "photo_urls": _validated_media_urls(data.get("photo_urls")),
        "attachments": _validated_attachments(data.get("attachments")),
        "marketplace": {
            "visibility": "private", "farmer_approved": False,
            "contact_name": "", "contact_phone": "", "availability": "",
            "asking_price": None, "currency": "KES", "approved_at": None,
        },
        "status": "active", "created_at": now, "updated_at": now,
    }
    if document["marketplace"]["visibility"] not in {"private", "farm", "market"}:
        raise APIError("Marketplace visibility must be private, farm or market.", 422, "animal_visibility_invalid")
    result = collection(ANIMALS).insert_one(document)
    document["_id"] = result.inserted_id
    collection(LIVESTOCK).update_one(
        {"_id": group["_id"], "owner_user_id": str(user_id), "farm_id": str(farm_id)},
        {"$inc": {"individual_count": 1}, "$set": {"updated_at": now}},
    )
    services.log_action(str(user_id), "shamba_animal_registered", {
        "farm_id": str(farm_id), "group_id": str(group_id), "animal_id": str(result.inserted_id),
    })
    return services.serialise(document)


def update_livestock_animal_record(user_id, farm_id, animal_id, data):
    _farm(user_id, farm_id)
    animal = _owned_animal(user_id, farm_id, animal_id)
    update = {}
    for field, limit in (("name", 100), ("breed", 100), ("source", 100),
                         ("identification_method", 60), ("mother_tag", 80),
                         ("father_tag", 80), ("notes", 1000), ("description", 1200)):

        if field in data:
            update[field] = _text(data, field, False, limit)
    if "animal_tag" in data:
        tag = _text(data, "animal_tag", True, 80).upper()
        duplicate = collection(ANIMALS).find_one({
            "_id": {"$ne": animal["_id"]}, "owner_user_id": str(user_id),
            "farm_id": str(farm_id), "animal_tag": tag, "status": {"$ne": "deleted"},
        })
        if duplicate:
            raise APIError("That animal tag is already registered on this farm.", 409, "animal_tag_exists")
        update["animal_tag"] = tag
    if "sex" in data:
        sex = _text(data, "sex", True, 12).lower()
        if sex not in {"female", "male", "unknown"}:
            raise APIError("sex must be female, male or unknown.", 422, "animal_sex_invalid")
        update["sex"] = sex
    for field in ("birth_date", "acquired_on"):
        if field in data:
            value = _text(data, field, False, 40)
            if value:
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    raise APIError(f"{field} must be an ISO date or timestamp.", 422, "animal_date_invalid")
            update[field] = value or None
    if "marketplace" in data:
        marketplace = data.get("marketplace")
        if not isinstance(marketplace, dict):
            raise APIError("marketplace must be an object.", 422, "animal_marketplace_invalid")
        visibility = str(marketplace.get("visibility") or "private").lower()
        if visibility not in {"private", "farm", "market"}:
            raise APIError("Visibility must be private, farm or market.", 422, "animal_visibility_invalid")
        approved = marketplace.get("farmer_approved") is True
        if visibility == "market" and (not approved or not str(marketplace.get("contact_phone") or "").strip()):
            raise APIError("Market publication requires explicit farmer approval and a contact phone.", 422, "animal_marketplace_consent_required")
        update["marketplace"] = {
            "visibility": visibility, "farmer_approved": approved if visibility == "market" else False,
            "contact_name": str(marketplace.get("contact_name") or "")[:100],
            "contact_phone": str(marketplace.get("contact_phone") or "")[:40],
            "availability": str(marketplace.get("availability") or "")[:300],
            "asking_price": _number(marketplace, "asking_price", False, 0.01),
            "currency": str(marketplace.get("currency") or "KES")[:8],
            "approved_at": _now() if visibility == "market" and approved else None,
        }
    if "weight_kg" in data:
        update["weight_kg"] = _number(data, "weight_kg", False, 0.001)
    if "status" in data:
        status = _text(data, "status", True, 20).lower()
        if status not in {"active", "sold", "deceased", "transferred"}:
            raise APIError("Choose active, sold, deceased or transferred.", 422, "animal_status_invalid")
        update["status"] = status
    if not update:
        raise APIError("No valid animal fields were supplied.", 422, "empty_animal_update")
    update["updated_at"] = _now()
    updated = collection(ANIMALS).find_one_and_update(
        {"_id": animal["_id"], "owner_user_id": str(user_id), "farm_id": str(farm_id)},
        {"$set": update}, return_document=True,
    )
    return services.serialise(updated)


def create_plot_record(user_id, farm_id, data):
    _farm(user_id, farm_id)
    name = _text(data, "name", True, 100)
    area = _number(data, "area", True, 0.000001)
    unit = _text(data, "area_unit") or "acres"
    if unit not in {"acres", "hectares", "square_metres"}:
        raise APIError("area_unit must be acres, hectares or square_metres.", 422, "plot_area_unit_invalid")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "name": name,
        "code": _text(data, "code", False, 40), "area": area, "area_unit": unit,
        "soil_type": _text(data, "soil_type", False, 80),
        "water_source": _text(data, "water_source", False, 100),
        "latitude": _number(data, "latitude", minimum=-90, maximum=90),
        "longitude": _number(data, "longitude", minimum=-180, maximum=180),
        "boundary": _geojson_boundary(data.get("boundary")),
        "notes": _text(data, "notes", False, 1000), "status": "active",
        "created_at": now, "updated_at": now,
    }
    result = collection(PLOTS).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(user_id, "shamba_plot_created", {"farm_id": str(farm_id), "plot_id": str(result.inserted_id)})
    return services.serialise(document)


def update_plot_record(user_id, farm_id, plot_id, data):
    _farm(user_id, farm_id)
    _owned_plot(user_id, farm_id, plot_id)
    update = {}
    if "name" in data:
        update["name"] = _text(data, "name", True, 100)
    if "code" in data:
        update["code"] = _text(data, "code", False, 40)
    if "area" in data:
        update["area"] = _number(data, "area", True, 0.000001)
    if "area_unit" in data:
        unit = _text(data, "area_unit", True, 30)
        if unit not in {"acres", "hectares", "square_metres"}:
            raise APIError("Invalid plot area unit.", 422, "plot_area_unit_invalid")
        update["area_unit"] = unit
    for field, maximum in (("soil_type", 80), ("water_source", 100), ("notes", 1000)):
        if field in data:
            update[field] = _text(data, field, False, maximum)
    for field, minimum, maximum in (("latitude", -90, 90), ("longitude", -180, 180)):
        if field in data:
            update[field] = _number(data, field, True, minimum, maximum)
    if "boundary" in data:
        update["boundary"] = _geojson_boundary(data.get("boundary"))
    if "status" in data:
        status = _text(data, "status", True, 20).lower()
        if status not in {"active", "fallow", "archived"}:
            raise APIError("Plot status must be active, fallow or archived.", 422, "plot_status_invalid")
        update["status"] = status
    if not update:
        raise APIError("No valid plot fields were supplied.", 422, "empty_plot_update")
    updated = collection(PLOTS).find_one_and_update(
        {"_id": _object_id(plot_id, "plot"), "owner_user_id": str(user_id), "farm_id": str(farm_id)},
        {"$set": {**update, "updated_at": _now()}},
        return_document=True,
    )
    if not updated:
        raise APIError("Plot not found in this farm.", 404, "plot_not_found")
    return services.serialise(updated)


def create_livestock_group_record(user_id, farm_id, data):
    _farm(user_id, farm_id)
    category = _text(data, "category", True, 30).lower()
    if category not in LIVESTOCK_TYPES:
        raise APIError("Choose a supported livestock category.", 422, "livestock_category_invalid")
    count = _number(data, "count", True, 1)
    if not count.is_integer():
        raise APIError("count must be a whole number of animals.", 422, "livestock_count_invalid")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id),
        "name": _text(data, "name", True, 100), "category": category,
        "breed": _text(data, "breed", False, 100), "count": int(count),
        "production_unit": _text(data, "production_unit", False, 40),
        "daily_production": _number(data, "daily_production"),
        "production_notes": _text(data, "production_notes", False, 500),
        "housing_type": _text(data, "housing_type", False, 80),
        "acquired_on": _text(data, "acquired_on", False, 40),
        "notes": _text(data, "notes", False, 1000),
        "status": "active", "created_at": now, "updated_at": now,
    }
    result = collection(LIVESTOCK).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(user_id, "shamba_livestock_group_created", {"farm_id": str(farm_id), "group_id": str(result.inserted_id)})
    return services.serialise(document)


def update_livestock_group_record(user_id, farm_id, group_id, data):
    _farm(user_id, farm_id)
    group = _owned_livestock(user_id, farm_id, group_id)
    update = {}
    for field, limit in (("name", 100), ("breed", 100), ("production_unit", 40), ("production_notes", 500), ("housing_type", 80), ("notes", 1000)):
        if field in data:
            update[field] = _text(data, field, field == "name", limit)
    if "count" in data:
        count = _number(data, "count", True, 1)
        if not count.is_integer():
            raise APIError("count must be a whole number of animals.", 422, "livestock_count_invalid")
        update["count"] = int(count)
    if "status" in data:
        status = _text(data, "status", True, 20).lower()
        if status not in {"active", "inactive", "archived"}:
            raise APIError("Choose active, inactive or archived.", 422, "livestock_status_invalid")
        update["status"] = status
    if not update:
        raise APIError("No valid livestock fields were supplied.", 422, "empty_livestock_update")
    updated = collection(LIVESTOCK).find_one_and_update(
        {"_id": group["_id"], "owner_user_id": str(user_id), "farm_id": str(farm_id)},
        {"$set": {**update, "updated_at": _now()}},
        return_document=True,
    )
    if not updated:
        raise APIError("Livestock group not found.", 404, "livestock_group_not_found")
    return services.serialise(updated)


def _create_calendar_reminder(user_id, title, description, when, reminder_minutes=15, all_day=False):
    if when is None:
        return None
    try:
        reminder = int(reminder_minutes or 0)
    except (TypeError, ValueError):
        raise APIError("reminder_minutes must be a whole number.", 422, "reminder_interval_invalid")
    if reminder not in REMINDER_OPTIONS:
        raise APIError("Reminder must be 0, 5, 10, 15, 30, 60 or 1440 minutes.", 422, "reminder_interval_invalid")
    end_at = when + (timedelta(days=1) if all_day else timedelta(hours=1))
    now = _now()
    event = {
        "user_id": str(user_id), "title": str(title)[:160],
        "description": str(description or "")[:4000], "category": "shamba",
        "start_at": when, "end_at": end_at, "all_day": bool(all_day),
        "location": "", "reminder_minutes": reminder, "status": "scheduled",
        "created_at": now, "updated_at": now,
    }
    result = collection("jumuiya_calendar_events").insert_one(event)
    return str(result.inserted_id)


def create_farm_task_record(user_id, farm_id, data):
    _farm(user_id, farm_id)
    title = _text(data, "title", True, 160)
    due_date = _text(data, "due_date", False, 40)
    due_at = _parse_when(due_date, "due_date") if due_date else None
    priority = _text(data, "priority") or "normal"
    if priority not in {"low", "normal", "high", "urgent"}:
        raise APIError("Choose a valid task priority.", 422, "task_priority_invalid")
    plot_id = _text(data, "plot_id", False, 80) or None
    if plot_id:
        _owned_plot(user_id, farm_id, plot_id)
    crop_id = _text(data, "crop_id", False, 80) or None
    if crop_id:
        services.get_crop(user_id, farm_id, crop_id)
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "title": title,
        "description": _text(data, "description", False, 1200),
        "category": _text(data, "category") or "general",
        "plot_id": plot_id, "crop_id": crop_id,
        "due_date": due_date or None, "priority": priority, "status": "pending",
        "reminder_minutes": int(data.get("reminder_minutes", 15) or 0),
        "reminder_status": "not_scheduled", "calendar_event_id": None,
        "created_at": now, "updated_at": now,
    }
    result = collection(TASKS).insert_one(document)
    document["_id"] = result.inserted_id
    if due_at is not None:
        try:
            all_day = len(due_date) == 10
            event_id = _create_calendar_reminder(
                user_id, "Farm task: " + title, document["description"],
                due_at, document["reminder_minutes"], all_day,
            )
            document["calendar_event_id"] = event_id
            document["reminder_status"] = "scheduled"
            collection(TASKS).update_one(
                {"_id": result.inserted_id, "owner_user_id": str(user_id), "farm_id": str(farm_id)},
                {"$set": {"calendar_event_id": event_id, "reminder_status": "scheduled"}},
            )
        except Exception:
            logger.exception("Unable to schedule calendar reminder for Shamba task %s", result.inserted_id)
            document["reminder_status"] = "retry_required"
            collection(TASKS).update_one(
                {"_id": result.inserted_id, "owner_user_id": str(user_id), "farm_id": str(farm_id)},
                {"$set": {"reminder_status": "retry_required"}},
            )
    services.log_action(user_id, "shamba_task_created", {"farm_id": str(farm_id), "task_id": str(result.inserted_id)})
    return services.serialise(document)


def update_farm_task_record(user_id, farm_id, task_id, data):
    _farm(user_id, farm_id)
    status = _text(data, "status", True, 30).lower()
    if status not in TASK_STATES:
        raise APIError("Choose a valid task status.", 422, "task_status_invalid")
    object_id = _object_id(task_id, "task")
    updated = collection(TASKS).find_one_and_update(
        {"_id": object_id, "owner_user_id": str(user_id), "farm_id": str(farm_id)},
        {"$set": {"status": status, "updated_at": _now()}},
        return_document=True,
    )
    if not updated:
        raise APIError("Task not found.", 404, "task_not_found")
    event_id = updated.get("calendar_event_id")
    if event_id:
        try:
            collection("jumuiya_calendar_events").update_one(
                {"_id": _object_id(event_id, "calendar_event"), "user_id": str(user_id)},
                {"$set": {"status": "completed" if status == "completed" else "cancelled" if status == "cancelled" else "scheduled", "updated_at": _now()}},
            )
        except Exception:
            logger.exception("Unable to update calendar reminder state for Shamba task %s", task_id)
    return services.serialise(updated)


def create_farm_ledger_record(user_id, farm_id, data):
    _farm(user_id, farm_id)
    entry_type = _text(data, "entry_type", True, 20).lower()
    if entry_type not in {"income", "expense"}:
        raise APIError("entry_type must be income or expense.", 422, "ledger_entry_type_invalid")
    amount = _number(data, "amount", True, 0.01)
    currency = _text(data, "currency") or "KES"
    if currency != "KES":
        raise APIError("Only KES is currently supported for farm ledger entries.", 422, "ledger_currency_invalid")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "entry_type": entry_type,
        "amount": round(amount, 2), "currency": currency,
        "category": _text(data, "category", True, 80),
        "description": _text(data, "description", False, 500),
        "plot_id": _text(data, "plot_id", False, 80) or None,
        "crop_id": _text(data, "crop_id", False, 80) or None,
        "occurred_at": _text(data, "occurred_at", False, 40) or now.isoformat(),
        "receipt_reference": _text(data, "receipt_reference", False, 120),
        "created_at": now, "updated_at": now,
    }
    result = collection(LEDGER).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(str(user_id), "shamba_ledger_entry_created", {
        "farm_id": str(farm_id), "entry_id": str(result.inserted_id), "entry_type": entry_type,
    })
    return services.serialise(document)


def create_livestock_production_record(user_id, farm_id, group_id, data):
    _farm(user_id, farm_id)
    group = _owned_livestock(user_id, farm_id, group_id)
    category = str(group.get("category") or "other").lower()
    record_type = _text(data, "record_type", True, 30).lower()
    allowed = PRODUCTION_TYPES.get(category, {"feed", "weight", "mortality", "birth", "production"})
    if record_type not in allowed:
        raise APIError("This production record type is not supported for the selected livestock category.", 422, "production_type_invalid")
    required_quantity = record_type in {"milk", "eggs", "feed", "weight"}
    quantity = _number(data, "quantity", required_quantity, 0.000001)
    animal_count = _number(data, "animal_count", False, 1)
    if animal_count is not None and not animal_count.is_integer():
        raise APIError("animal_count must be a whole number.", 422, "animal_count_invalid")
    recorded_at = _parse_when(data.get("recorded_at"), "recorded_at", True)
    default_unit = {"milk": "litres", "eggs": "eggs", "feed": "kg", "weight": "kg", "mortality": "animals", "birth": "animals", "hatch": "chicks"}.get(record_type, "units")
    animal_id = _text(data, "animal_id", False, 80)
    animal = _owned_animal(user_id, farm_id, animal_id) if animal_id else None
    if animal and str(animal.get("group_id")) != str(group_id):
        raise APIError("The selected animal does not belong to this livestock group.", 422, "animal_group_mismatch")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "group_id": str(group_id),
        "group_name": group.get("name") or "", "livestock_category": category,
        "animal_id": str(animal["_id"]) if animal else None,
        "animal_tag": animal.get("animal_tag") if animal else _text(data, "animal_ref", False, 80),
        "record_type": record_type, "quantity": quantity, "unit": _text(data, "unit") or default_unit,
        "animal_count": int(animal_count) if animal_count is not None else None,
        "animal_ref": _text(data, "animal_ref", False, 80),
        "recorded_at": recorded_at, "cost": _number(data, "cost"),
        "notes": _text(data, "notes", False, 1200),
        "created_at": now, "updated_at": now,
    }
    result = collection(LIVESTOCK_PRODUCTION).insert_one(document)
    document["_id"] = result.inserted_id
    return services.serialise(document)


def create_veterinary_record(user_id, farm_id, group_id, data):
    _farm(user_id, farm_id)
    group = _owned_livestock(user_id, farm_id, group_id)
    record_type = _text(data, "record_type", True, 30).lower()
    if record_type not in VETERINARY_TYPES:
        raise APIError("Choose a valid veterinary record type.", 422, "veterinary_type_invalid")
    occurred_at = _parse_when(data.get("occurred_at"), "occurred_at", True)
    next_due_raw = _text(data, "next_due_at", False, 40)
    next_due = _parse_when(next_due_raw, "next_due_at") if next_due_raw else None
    animal_id = _text(data, "animal_id", False, 80)
    animal = _owned_animal(user_id, farm_id, animal_id) if animal_id else None
    if animal and str(animal.get("group_id")) != str(group_id):
        raise APIError("The selected animal does not belong to this livestock group.", 422, "animal_group_mismatch")
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "group_id": str(group_id),
        "group_name": group.get("name") or "", "livestock_category": group.get("category"),
        "animal_id": str(animal["_id"]) if animal else None,
        "animal_tag": animal.get("animal_tag") if animal else _text(data, "animal_ref", False, 80),
        "record_type": record_type, "animal_ref": _text(data, "animal_ref", False, 80),
        "diagnosis": _text(data, "diagnosis", False, 500),
        "treatment": _text(data, "treatment", False, 1000),
        "medicine": _text(data, "medicine", False, 160),
        "provider": _text(data, "provider", False, 160),
        "occurred_at": occurred_at, "next_due_at": next_due,
        "outcome": _text(data, "outcome", False, 500), "cost": _number(data, "cost"),
        "notes": _text(data, "notes", False, 1200),
        "reminder_status": "not_scheduled", "calendar_event_id": None,
        "created_at": now, "updated_at": now,
    }
    result = collection(VETERINARY).insert_one(document)
    document["_id"] = result.inserted_id
    if next_due is not None:
        try:
            event_id = _create_calendar_reminder(
                user_id, "Livestock follow-up: " + record_type,
                document["treatment"] or document["diagnosis"] or "Veterinary follow-up for " + str(group.get("name") or "livestock"),
                next_due, data.get("reminder_minutes", 60), len(next_due_raw) == 10,
            )
            document["calendar_event_id"] = event_id
            document["reminder_status"] = "scheduled"
            collection(VETERINARY).update_one(
                {"_id": result.inserted_id, "owner_user_id": str(user_id), "farm_id": str(farm_id)},
                {"$set": {"calendar_event_id": event_id, "reminder_status": "scheduled"}},
            )
        except Exception:
            logger.exception("Unable to schedule veterinary follow-up reminder for record %s", result.inserted_id)
            document["reminder_status"] = "retry_required"
            collection(VETERINARY).update_one(
                {"_id": result.inserted_id, "owner_user_id": str(user_id), "farm_id": str(farm_id)},
                {"$set": {"reminder_status": "retry_required"}},
            )
    return services.serialise(document)


def record_crop_lifecycle(user_id, farm_id, crop_id, data):
    _farm(user_id, farm_id)
    crop = services.get_crop(user_id, farm_id, crop_id)
    stage = _text(data, "stage", True, 40).lower()
    if stage not in CROP_LIFECYCLE_STAGES:
        raise APIError("Choose a valid crop lifecycle stage.", 422, "crop_lifecycle_stage_invalid")
    current = str(crop.get("lifecycle_stage") or "").lower()
    if current and current in CROP_LIFECYCLE_STAGES:
        if stage != "failed" and CROP_LIFECYCLE_STAGES.index(stage) < CROP_LIFECYCLE_STAGES.index(current):
            raise APIError("Crop lifecycle stages cannot move backwards. Record a correction in the notes instead.", 409, "crop_lifecycle_regression")
    recorded_at = _parse_when(data.get("recorded_at"), "recorded_at") or _now()
    notes = _text(data, "notes", False, 1200)
    now = _now()
    document = {
        "owner_user_id": str(user_id), "farm_id": str(farm_id), "crop_id": str(crop_id),
        "crop_name": crop.get("name") or "Crop", "stage": stage,
        "recorded_at": recorded_at, "notes": notes,
        "source": "manual", "photo_file_id": None,
        "created_at": now, "ai_review_status": "not_required",
    }
    result = collection("jumuiya_shamba_crop_journey").insert_one(document)
    document["_id"] = result.inserted_id
    status = "failed" if stage == "failed" else "harvested" if stage in {"post_harvest", "completed"} else "ready_to_harvest" if stage in {"harvesting", "maturity"} else "growing" if stage not in {"land_clearing", "ploughing", "harrowing", "planting"} else "planned"
    services.update_crop(user_id, farm_id, crop_id, {"lifecycle_stage": stage, "status": status})
    return services.serialise(document)


@shamba_operations_bp.get("/farms/<farm_id>/plots")
@require_authenticated
def list_plots(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    return ok(_list(PLOTS, user_id, farm_id))


@shamba_operations_bp.get("/farms/<farm_id>/plots/<plot_id>")
@require_authenticated
def get_plot(farm_id, plot_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    plot = services.serialise(_owned_plot(user_id, farm_id, plot_id))
    crops = [crop for crop in services.list_crops(user_id, farm_id) if str(crop.get("plot_id") or "") == str(plot_id)]
    return ok({"plot": plot, "crops": crops, "crop_count": len(crops)})


@shamba_operations_bp.get("/farms/<farm_id>/plots/<plot_id>/crops")
@require_authenticated
def list_plot_crops(farm_id, plot_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    _owned_plot(user_id, farm_id, plot_id)
    crops = [crop for crop in services.list_crops(user_id, farm_id) if str(crop.get("plot_id") or "") == str(plot_id)]
    return ok(crops)


@shamba_operations_bp.patch("/farms/<farm_id>/plots/<plot_id>")
@require_authenticated
def patch_plot(farm_id, plot_id):
    return ok(update_plot_record(str(current_user_id()), farm_id, plot_id, _body()), "Plot updated.")


@shamba_operations_bp.delete("/farms/<farm_id>/plots/<plot_id>")
@require_authenticated
def archive_plot(farm_id, plot_id):
    return ok(update_plot_record(str(current_user_id()), farm_id, plot_id, {"status": "archived"}), "Plot archived.")


@shamba_operations_bp.get("/farms/<farm_id>/livestock")
@require_authenticated
def list_livestock(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    return ok(_list(LIVESTOCK, user_id, farm_id))


@shamba_operations_bp.patch("/farms/<farm_id>/livestock/<group_id>")
@require_authenticated
def patch_livestock_group(farm_id, group_id):
    updated = update_livestock_group_record(str(current_user_id()), farm_id, group_id, _body())
    return ok(updated, "Livestock group updated.")


@shamba_operations_bp.get("/farms/<farm_id>/livestock/<group_id>/animals")
@require_authenticated
def list_livestock_animals(farm_id, group_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    _owned_livestock(user_id, farm_id, group_id)
    items = list(collection(ANIMALS).find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "group_id": str(group_id),
        "status": {"$ne": "deleted"},
    }).sort("created_at", -1).limit(1000))
    return ok(services.serialise_many(items))


@shamba_operations_bp.post("/farms/<farm_id>/livestock/<group_id>/animals")
@require_authenticated
def create_livestock_animal(farm_id, group_id):
    return created(create_livestock_animal_record(str(current_user_id()), farm_id, group_id, _body()), "Animal registered.")


@shamba_operations_bp.patch("/farms/<farm_id>/animals/<animal_id>")
@require_authenticated
def update_livestock_animal(farm_id, animal_id):
    return ok(update_livestock_animal_record(str(current_user_id()), farm_id, animal_id, _body()), "Animal record updated.")


@shamba_operations_bp.get("/farms/<farm_id>/livestock/<group_id>/production")
@require_authenticated
def list_livestock_production(farm_id, group_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    _owned_livestock(user_id, farm_id, group_id)
    items = list(collection(LIVESTOCK_PRODUCTION).find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "group_id": str(group_id),
    }).sort("recorded_at", -1).limit(500))
    return ok(services.serialise_many(items))


@shamba_operations_bp.post("/farms/<farm_id>/livestock/<group_id>/production")
@require_authenticated
def add_livestock_production(farm_id, group_id):
    return created(create_livestock_production_record(str(current_user_id()), farm_id, group_id, _body()), "Production record saved.")


@shamba_operations_bp.get("/farms/<farm_id>/livestock/<group_id>/veterinary")
@require_authenticated
def list_veterinary_records(farm_id, group_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    _owned_livestock(user_id, farm_id, group_id)
    items = list(collection(VETERINARY).find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "group_id": str(group_id),
    }).sort("occurred_at", -1).limit(500))
    return ok(services.serialise_many(items))


@shamba_operations_bp.post("/farms/<farm_id>/livestock/<group_id>/veterinary")
@require_authenticated
def add_veterinary_record(farm_id, group_id):
    return created(create_veterinary_record(str(current_user_id()), farm_id, group_id, _body()), "Veterinary record saved.")


@shamba_operations_bp.get("/farms/<farm_id>/crops/<crop_id>/lifecycle")
@require_authenticated
def list_crop_lifecycle(farm_id, crop_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    services.get_crop(user_id, farm_id, crop_id)
    items = list(collection("jumuiya_shamba_crop_journey").find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id)
    }).sort("recorded_at", -1).limit(200))
    return ok(services.serialise_many(items))


@shamba_operations_bp.post("/farms/<farm_id>/crops/<crop_id>/lifecycle")
@require_authenticated
def add_crop_lifecycle(farm_id, crop_id):
    return created(record_crop_lifecycle(str(current_user_id()), farm_id, crop_id, _body()), "Crop lifecycle stage recorded.")


REPRODUCTION_EVENT_TYPES = {"heat_detected", "mating", "pregnancy_check", "pregnancy_confirmed", "pregnancy_negative", "expected_delivery", "birth", "miscarriage", "stillbirth", "reproductive_treatment", "postpartum_check"}

def create_animal_reproduction_record(user_id, farm_id, group_id, data):
    _farm(user_id, farm_id)
    group = _owned_livestock(user_id, farm_id, group_id)
    event_type = _text(data, "event_type", True, 40).lower()
    if event_type not in REPRODUCTION_EVENT_TYPES:
        raise APIError("Choose a supported reproductive event.", 422, "reproduction_event_invalid")
    animal = _owned_animal(user_id, farm_id, _text(data, "animal_id", True, 80))
    if str(animal.get("group_id")) != str(group_id):
        raise APIError("The animal does not belong to this livestock group.", 422, "animal_group_mismatch")
    if animal.get("sex") == "male" and event_type in {"heat_detected", "pregnancy_check", "pregnancy_confirmed", "pregnancy_negative", "birth", "miscarriage", "stillbirth", "postpartum_check"}:
        raise APIError("This reproductive event requires a female animal.", 422, "reproduction_sex_mismatch")
    partner_id = _text(data, "partner_animal_id", False, 80)
    partner = _owned_animal(user_id, farm_id, partner_id) if partner_id else None
    occurred_at = _parse_when(data.get("occurred_at"), "occurred_at", True)
    expected = _parse_when(data.get("expected_delivery_at"), "expected_delivery_at")
    if event_type == "pregnancy_confirmed" and expected is None:
        raise APIError("Expected delivery date is required.", 422, "expected_delivery_required")
    now = _now()
    record = {"owner_user_id": str(user_id), "farm_id": str(farm_id), "group_id": str(group_id), "animal_id": str(animal["_id"]), "animal_tag": animal.get("animal_tag"), "partner_animal_id": str(partner["_id"]) if partner else None, "partner_animal_tag": partner.get("animal_tag") if partner else _text(data, "partner_tag", False, 80), "event_type": event_type, "occurred_at": occurred_at, "expected_delivery_at": expected, "confirmation_method": _text(data, "confirmation_method", False, 80), "result": _text(data, "result", False, 300), "provider": _text(data, "provider", False, 160), "cost": _number(data, "cost"), "notes": _text(data, "notes", False, 1200), "offspring": [], "created_at": now, "updated_at": now}
    if event_type == "birth":
        children = data.get("offspring")
        if not isinstance(children, list) or not 1 <= len(children) <= 20:
            raise APIError("Birth requires 1 to 20 offspring entries.", 422, "offspring_required")
        for child in children:
            if not isinstance(child, dict):
                raise APIError("Offspring entries must be objects.", 422, "offspring_invalid")
            sex = str(child.get("sex") or "unknown").lower()
            if sex not in {"female", "male", "unknown"}:
                raise APIError("Invalid offspring sex.", 422, "offspring_sex_invalid")
            tag = str(child.get("animal_tag") or ("AN-" + str(ObjectId()))).upper()
            if collection(ANIMALS).find_one({"owner_user_id": str(user_id), "farm_id": str(farm_id), "animal_tag": tag, "status": {"$ne": "deleted"}}):
                raise APIError("Offspring tag already exists.", 409, "animal_tag_exists")
            child_doc = {"owner_user_id": str(user_id), "farm_id": str(farm_id), "group_id": str(group_id), "animal_tag": tag, "name": str(child.get("name") or "")[:100], "species": animal.get("species") or group.get("category"), "breed": animal.get("breed") or group.get("breed") or "", "sex": sex, "birth_date": occurred_at.date().isoformat(), "source": "born_on_farm", "weight_kg": _number(child, "weight_kg", False, 0.001), "mother_animal_id": str(animal["_id"]), "mother_tag": animal.get("animal_tag"), "father_animal_id": str(partner["_id"]) if partner else None, "father_tag": partner.get("animal_tag") if partner else record["partner_animal_tag"], "photo_urls": [], "attachments": [], "marketplace": {"visibility": "private"}, "status": "active", "created_at": now, "updated_at": now}
            inserted = collection(ANIMALS).insert_one(child_doc)
            record["offspring"].append({"animal_id": str(inserted.inserted_id), "animal_tag": tag, "sex": sex})
        collection(LIVESTOCK).update_one({"_id": group["_id"]}, {"$inc": {"individual_count": len(children), "count": len(children)}, "$set": {"updated_at": now}})
    result = collection(REPRODUCTION).insert_one(record)
    record["_id"] = result.inserted_id
    return services.serialise(record)

@shamba_operations_bp.get("/farms/<farm_id>/livestock/<group_id>/reproduction")
@require_authenticated
def list_animal_reproduction(farm_id, group_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    _owned_livestock(user_id, farm_id, group_id)
    return ok(services.serialise_many(list(collection(REPRODUCTION).find({"owner_user_id": user_id, "farm_id": str(farm_id), "group_id": str(group_id)}).sort("occurred_at", -1).limit(1000))))

@shamba_operations_bp.post("/farms/<farm_id>/livestock/<group_id>/reproduction")
@require_authenticated
def add_animal_reproduction(farm_id, group_id):
    return created(create_animal_reproduction_record(str(current_user_id()), farm_id, group_id, _body()), "Reproductive event recorded.")
