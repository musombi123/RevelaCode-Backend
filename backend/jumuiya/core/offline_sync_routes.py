"""Authenticated batch-sync routes for Jumuiya native clients."""
from __future__ import annotations

from flask import Blueprint, request

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.jumuiya.core.responses import ok

from .offline_sync import (
    MAX_BATCH_ITEMS,
    OfflineSyncValidationError,
    event_status,
    ingest_offline_batch,
)

offline_sync_bp = Blueprint("jumuiya_offline_sync", __name__)


@offline_sync_bp.post("/batch")
@require_authenticated
def sync_batch():
    if request.content_length and request.content_length > 5 * 1024 * 1024:
        raise APIError("Sync batch exceeds the 5 MB limit.", 413, "sync_batch_too_large")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise APIError("JSON object is required.", 400, "invalid_json")
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise APIError("items must be a non-empty array.", 422, "sync_items_required")
    if len(items) > MAX_BATCH_ITEMS:
        raise APIError(f"At most {MAX_BATCH_ITEMS} events may be sent in one batch.", 422, "sync_batch_limit")
    try:
        result = ingest_offline_batch(
            current_user_id(),
            payload.get("device_id"),
            items,
        )
    except OfflineSyncValidationError as error:
        raise APIError(str(error), 422, "sync_validation_error")
    return ok(result, "Offline sync batch processed.")


@offline_sync_bp.get("/events/<event_id>")
@require_authenticated
def get_event_status(event_id: str):
    result = event_status(current_user_id(), event_id)
    if result is None:
        raise APIError("Sync event not found.", 404, "sync_event_not_found")
    return ok(result)
