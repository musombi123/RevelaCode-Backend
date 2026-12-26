"""Shamba Farmer OS operational records.

These collections are farm-scoped and owner-scoped. Existing crop, harvest,
weather, trust and marketplace records remain the source of truth for those
domains; this module adds the missing plot, livestock, task and farm-ledger
primitives without duplicating them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request

from backend.jumuiya.core.permissions import require_authenticated, current_user_id
from backend.jumuiya.core.responses import ok, created
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.database import collection
from backend.jumuiya.shamba import services

shamba_operations_bp = Blueprint("jumuiya_shamba_operations", __name__, url_prefix="/operations")

PLOTS = "jumuiya_shamba_plots"
LIVESTOCK = "jumuiya_shamba_livestock"
TASKS = "jumuiya_shamba_operations_tasks"
LEDGER = "jumuiya_shamba_ledger"
TASK_STATES = {"pending", "in_progress", "completed", "cancelled"}
LIVESTOCK_TYPES = {"dairy", "poultry", "goats", "sheep", "pigs", "fish", "bees", "other"}


def _now():
    return datetime.now(timezone.utc)


def _farm(user_id, farm_id):
    return services.get_farm(str(user_id), str(farm_id))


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
    except (TypeError, ValueError):
        raise APIError(f"{key} must be numeric.", 422, "validation_error")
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
    tasks = _list(TASKS, user_id, farm_id)
    ledger = _list(LEDGER, user_id, farm_id, 500)
    income = sum(float(x.get("amount") or 0) for x in ledger if x.get("entry_type") == "income")
    expenses = sum(float(x.get("amount") or 0) for x in ledger if x.get("entry_type") == "expense")
    return ok({
        "farm": farm, "plots": plots, "livestock": livestock, "tasks": tasks,
        "ledger": ledger, "summary": {
            "plot_count": len(plots), "livestock_groups": len(livestock),
            "open_tasks": sum(x.get("status") in {"pending", "in_progress"} for x in tasks),
            "income": round(income, 2), "expenses": round(expenses, 2),
            "net_cashflow": round(income - expenses, 2),
        }
    })


@shamba_operations_bp.post("/farms/<farm_id>/plots")
@require_authenticated
def create_plot(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    data = _body()
    name = _text(data, "name", True, 100)
    area = _number(data, "area", True, 0.000001)
    unit = _text(data, "area_unit") or "acres"
    if unit not in {"acres", "hectares", "square_metres"}:
        raise APIError("area_unit must be acres, hectares or square_metres.", 422, "plot_area_unit_invalid")
    now = _now()
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id), "name": name,
        "code": _text(data, "code", False, 40), "area": area, "area_unit": unit,
        "soil_type": _text(data, "soil_type", False, 80),
        "water_source": _text(data, "water_source", False, 100),
        "latitude": _number(data, "latitude", minimum=-90, maximum=90),
        "longitude": _number(data, "longitude", minimum=-180, maximum=180),
        "notes": _text(data, "notes", False, 1000), "status": "active",
        "created_at": now, "updated_at": now,
    }
    result = collection(PLOTS).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(user_id, "shamba_plot_created", {"farm_id": str(farm_id), "plot_id": str(result.inserted_id)})
    return created(services.serialise(document), "Farm plot created.")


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
    now = _now()
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id), "title": title,
        "description": _text(data, "description", False, 1200),
        "category": _text(data, "category") or "general",
        "plot_id": _text(data, "plot_id", False, 80) or None,
        "crop_id": _text(data, "crop_id", False, 80) or None,
        "due_date": due_date or None, "priority": priority, "status": "pending",
        "created_at": now, "updated_at": now,
    }
    result = collection(TASKS).insert_one(document)
    document["_id"] = result.inserted_id
    services.log_action(user_id, "shamba_task_created", {"farm_id": str(farm_id), "task_id": str(result.inserted_id)})
    return created(services.serialise(document), "Farm task created.")


@shamba_operations_bp.patch("/farms/<farm_id>/tasks/<task_id>")
@require_authenticated
def update_farm_task(farm_id, task_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    try:
        object_id = ObjectId(str(task_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid task identifier.", 400, "task_id_invalid")
    status = _text(_body(), "status", True, 30).lower()
    if status not in TASK_STATES:
        raise APIError("Choose a valid task status.", 422, "task_status_invalid")
    updated = collection(TASKS).find_one_and_update(
        {"_id": object_id, "owner_user_id": user_id, "farm_id": str(farm_id)},
        {"$set": {"status": status, "updated_at": _now()}},
        return_document=True,
    )
    if not updated:
        raise APIError("Task not found.", 404, "task_not_found")
    return ok(services.serialise(updated), "Farm task updated.")


@shamba_operations_bp.post("/farms/<farm_id>/ledger")
@require_authenticated
def create_ledger_entry(farm_id):
    user_id = str(current_user_id())
    _farm(user_id, farm_id)
    data = _body()
    entry_type = _text(data, "entry_type", True, 20).lower()
    if entry_type not in {"income", "expense"}:
        raise APIError("entry_type must be income or expense.", 422, "ledger_entry_type_invalid")
    amount = _number(data, "amount", True, 0.01)
    currency = _text(data, "currency") or "KES"
    if currency != "KES":
        raise APIError("Only KES is currently supported for farm ledger entries.", 422, "ledger_currency_invalid")
    now = _now()
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id), "entry_type": entry_type,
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
    services.log_action(user_id, "shamba_ledger_entry_created", {"farm_id": str(farm_id), "entry_id": str(result.inserted_id), "entry_type": entry_type})
    return created(services.serialise(document), "Farm financial entry recorded.")
