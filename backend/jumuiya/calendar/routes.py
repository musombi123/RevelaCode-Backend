from __future__ import annotations

from datetime import datetime, timezone, timedelta
import logging
from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import require_authenticated, current_user_id
from backend.jumuiya.core.responses import ok
from backend.jumuiya.notifications.services import notify

calendar_bp = Blueprint("jumuiya_calendar", __name__)
logger = logging.getLogger(__name__)

CATEGORIES = {"personal", "faith", "education", "biashara", "shamba", "community", "other"}
REMINDER_OPTIONS = {0, 5, 10, 15, 30, 60, 1440}
EDITABLE_FIELDS = {"title", "description", "category", "start_at", "end_at", "all_day", "location", "reminder_minutes", "status"}


def _body():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise APIError("A JSON object is required.", 400, "invalid_json")
    return value


def _parse_datetime(value, field):
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value or "").strip()
        if not raw:
            raise APIError(f"{field} is required.", 400, "calendar_datetime_required")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise APIError(f"{field} must be a valid ISO date-time.", 400, "calendar_datetime_invalid") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize(data, existing=None):
    current = dict(existing or {})
    incoming = {key: value for key, value in data.items() if key in EDITABLE_FIELDS}
    current.update(incoming)

    title = str(current.get("title") or "").strip()
    if not title:
        raise APIError("Event title is required.", 400, "calendar_title_required")
    if len(title) > 160:
        raise APIError("Event title must be 160 characters or fewer.", 400, "calendar_title_too_long")

    category = str(current.get("category") or "personal").strip().lower()
    if category not in CATEGORIES:
        raise APIError("Choose a valid calendar category.", 400, "calendar_category_invalid")

    start_at = _parse_datetime(current.get("start_at"), "Start time")
    end_at = _parse_datetime(current.get("end_at"), "End time")
    if end_at <= start_at:
        raise APIError("End time must be after the start time.", 400, "calendar_time_order_invalid")

    try:
        reminder = int(current.get("reminder_minutes", 10) or 0)
    except (TypeError, ValueError) as exc:
        raise APIError("Choose a valid reminder interval.", 400, "calendar_reminder_invalid") from exc
    if reminder not in REMINDER_OPTIONS:
        raise APIError("Reminder must be 0, 5, 10, 15, 30, 60 or 1440 minutes.", 400, "calendar_reminder_invalid")

    status = str(current.get("status") or "scheduled").strip().lower()
    if status not in {"scheduled", "completed", "cancelled"}:
        raise APIError("Choose a valid event status.", 400, "calendar_status_invalid")

    return {
        "title": title,
        "description": str(current.get("description") or "").strip()[:4000],
        "category": category,
        "start_at": start_at,
        "end_at": end_at,
        "all_day": bool(current.get("all_day", False)),
        "location": str(current.get("location") or "").strip()[:240],
        "reminder_minutes": reminder,
        "status": status,
    }


def _serialize(document):
    result = dict(document)
    result["id"] = str(result.pop("_id", result.get("id", "")))
    for key in ("start_at", "end_at", "created_at", "updated_at"):
        value = result.get(key)
        if hasattr(value, "astimezone"):
            result[key] = value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return result


def _owned_event(user_id, event_id):
    try:
        oid = ObjectId(event_id)
    except (InvalidId, TypeError):
        raise APIError("Calendar event was not found.", 404, "calendar_event_not_found")
    event = collection("jumuiya_calendar_events").find_one({"_id": oid, "user_id": str(user_id)})
    if not event:
        raise APIError("Calendar event was not found.", 404, "calendar_event_not_found")
    return event


def _dispatch_due_reminders(user_id):
    """Create each due in-app reminder once when the owner opens the calendar."""
    now = datetime.now(timezone.utc)
    candidates = collection("jumuiya_calendar_events").find({
        "user_id": str(user_id),
        "status": "scheduled",
        "start_at": {"$gte": now, "$lte": now + timedelta(days=1)},
        "reminder_minutes": {"$gt": 0},
        "reminder_sent_at": {"$exists": False},
    }).limit(100)
    for event in candidates:
        reminder_at = event["start_at"] - timedelta(minutes=int(event.get("reminder_minutes") or 0))
        if reminder_at > now:
            continue
        event_id = str(event.get("_id") or "")
        try:
            notify(user_id, {
                "title": "Upcoming: " + str(event.get("title") or "Calendar event"),
                "message": "Your event starts at " + event["start_at"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z") + ".",
                "type": "calendar_reminder",
                "data": {"calendar_event_id": event_id, "category": event.get("category", "personal")},
            })
        except Exception:
            # Calendar reads must remain available when the notification store is
            # temporarily unavailable. Leave the reminder unmarked so it can retry.
            logger.exception("Unable to dispatch calendar reminder for event %s", event_id)
            continue

        collection("jumuiya_calendar_events").update_one(
            {"_id": event["_id"], "user_id": str(user_id), "reminder_sent_at": {"$exists": False}},
            {"$set": {"reminder_sent_at": now}},
        )

@calendar_bp.get("/events")
@require_authenticated
def list_events():
    user_id = current_user_id()
    _dispatch_due_reminders(user_id)
    query = {"user_id": str(user_id)}
    start_raw = request.args.get("from")
    end_raw = request.args.get("to")
    if start_raw:
        query["end_at"] = {"$gte": _parse_datetime(start_raw, "from")}
    if end_raw:
        query.setdefault("start_at", {})
        query["start_at"]["$lte"] = _parse_datetime(end_raw, "to")
    category = str(request.args.get("category") or "").strip().lower()
    if category:
        if category not in CATEGORIES:
            raise APIError("Choose a valid calendar category.", 400, "calendar_category_invalid")
        query["category"] = category
    try:
        limit = min(max(int(request.args.get("limit", 300)), 1), 500)
    except (TypeError, ValueError):
        limit = 300
    documents = collection("jumuiya_calendar_events").find(query).sort("start_at", 1).limit(limit)
    return ok({"events": [_serialize(item) for item in documents]})


@calendar_bp.post("/events")
@require_authenticated
def create_event():
    user_id = str(current_user_id())
    now = datetime.now(timezone.utc)
    document = _normalize(_body())
    document.update({"user_id": user_id, "created_at": now, "updated_at": now})
    result = collection("jumuiya_calendar_events").insert_one(document)
    document["_id"] = result.inserted_id
    return ok({"event": _serialize(document)}, "Calendar event created.")


@calendar_bp.patch("/events/<event_id>")
@require_authenticated
def update_event(event_id):
    user_id = str(current_user_id())
    existing = _owned_event(user_id, event_id)
    updated = _normalize(_body(), existing)
    updated["updated_at"] = datetime.now(timezone.utc)
    collection("jumuiya_calendar_events").update_one(
        {"_id": existing["_id"], "user_id": user_id},
        {"$set": updated},
    )
    existing.update(updated)
    return ok({"event": _serialize(existing)}, "Calendar event updated.")


@calendar_bp.delete("/events/<event_id>")
@require_authenticated
def delete_event(event_id):
    user_id = str(current_user_id())
    existing = _owned_event(user_id, event_id)
    collection("jumuiya_calendar_events").delete_one(
        {"_id": existing["_id"], "user_id": user_id}
    )
    return ok({"id": event_id, "deleted": True}, "Calendar event deleted.")
