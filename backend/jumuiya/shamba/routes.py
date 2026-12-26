from __future__ import annotations

from io import BytesIO
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import cloudinary
from cloudinary import uploader
from PIL import Image, UnidentifiedImageError
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, request, send_file

from backend.jumuiya.core.permissions import (
    require_authenticated,
    require_roles,
    current_user_id,
)

from backend.jumuiya.core.responses import (
    ok,
    created,
)

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.health import database_health
from backend.revenue.subscriptions import require_revenue_entitlement
from backend.db import get_db
from backend.jumuiya.core.database import collection
from gridfs import GridFSBucket
from werkzeug.utils import secure_filename

from backend.jumuiya.shamba.weather_service import get_farm_weather
from backend.jumuiya.shamba.media_validation import validate_shamba_media_signature

from backend.jumuiya.shamba import (
    schemas,
    services,
)
from backend.jumuiya.shamba.operations import shamba_operations_bp
from backend.jumuiya.shamba.trust_routes import (
    shamba_trust_bp,
    require_farm_rights_review,
)


shamba_bp = Blueprint(
    "jumuiya_shamba",
    __name__,
)
shamba_bp.register_blueprint(shamba_trust_bp)
shamba_bp.register_blueprint(shamba_operations_bp)

CROP_JOURNEY_BUCKET = "jumuiya_shamba_crop_media"
CROP_JOURNEY_STAGES = {
    "land_clearing", "ploughing", "harrowing", "planting", "germination",
    "weeding", "fertilising", "pest_monitoring", "disease_monitoring",
    "flowering", "fruiting", "maturity", "harvesting", "post_harvest",
}
CROP_TASK_STATUSES = {"pending", "in_progress", "completed", "cancelled"}


def _journey_crop_or_404(user_id, farm_id, crop_id):
    services.get_farm(user_id, farm_id)
    crops = services.list_crops(user_id, farm_id)
    crop = next((item for item in crops if str(item.get("id") or item.get("_id")) == str(crop_id)), None)
    if not crop:
        raise APIError("Crop not found in this farm.", 404, "crop_not_found")
    return crop


def _journey_collection(name):
    return get_db()[name]


@shamba_bp.get("/farms/<farm_id>/crops/<crop_id>/journey")
@require_authenticated
@require_farm_rights_review
def get_crop_journey(farm_id, crop_id):
    user_id = str(current_user_id())
    crop = _journey_crop_or_404(user_id, farm_id, crop_id)
    stages = list(_journey_collection("jumuiya_shamba_crop_journey").find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id),
    }).sort("recorded_at", -1).limit(200))
    tasks = list(_journey_collection("jumuiya_shamba_crop_tasks").find({
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id),
    }).sort("created_at", -1).limit(200))
    return ok({"crop": crop, "stages": services.serialise_many(stages), "tasks": services.serialise_many(tasks)})


@shamba_bp.post("/farms/<farm_id>/crops/<crop_id>/journey/photos")
@require_authenticated
@require_farm_rights_review
def upload_crop_stage_photo(farm_id, crop_id):
    user_id = str(current_user_id())
    crop = _journey_crop_or_404(user_id, farm_id, crop_id)
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        raise APIError("Choose a crop-stage photo to upload.", 400, "crop_photo_required")
    filename = secure_filename(uploaded.filename)
    extension = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    allowed = {
        ".jpg": ("image/jpeg", b"\\xff\\xd8\\xff"),
        ".jpeg": ("image/jpeg", b"\\xff\\xd8\\xff"),
        ".png": ("image/png", b"\\x89PNG\\r\\n\\x1a\\n"),
        ".webp": ("image/webp", b"RIFF"),
    }.get(extension)
    if not allowed:
        raise APIError("Crop photos must be JPG, PNG or WebP.", 415, "crop_photo_type_invalid")
    content = uploaded.stream.read(10 * 1024 * 1024 + 1)
    if not content or len(content) > 10 * 1024 * 1024:
        raise APIError("Crop photos must be between 1 byte and 10 MB.", 413, "crop_photo_size_invalid")
    content_type, signature = allowed
    if not content.startswith(signature):
        raise APIError("The uploaded content does not match the selected image type.", 415, "crop_photo_invalid")
    stage = str(request.form.get("stage") or "").strip().lower()
    if stage not in CROP_JOURNEY_STAGES:
        raise APIError("Select a valid crop growth stage.", 422, "crop_stage_invalid")
    recorded_date = str(request.form.get("recorded_date") or "").strip()
    try:
        recorded_at = datetime.fromisoformat(recorded_date.replace("Z", "+00:00")) if recorded_date else datetime.now(timezone.utc)
    except ValueError:
        raise APIError("Enter a valid observation date.", 422, "crop_stage_date_invalid")
    if recorded_at.tzinfo is None:
        recorded_at = recorded_at.replace(tzinfo=timezone.utc)
    notes = str(request.form.get("notes") or "").strip()[:2000]
    bucket = GridFSBucket(get_db(), bucket_name=CROP_JOURNEY_BUCKET)
    file_id = bucket.upload_from_stream(filename, BytesIO(content), metadata={
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id),
        "purpose": "shamba_crop_stage", "stage": stage, "content_type": content_type,
    })
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id),
        "crop_name": crop.get("name") or crop.get("crop_name") or "Crop",
        "stage": stage, "recorded_at": recorded_at, "notes": notes,
        "photo_file_id": str(file_id), "photo_filename": filename,
        "content_type": content_type, "created_at": datetime.now(timezone.utc),
        "ai_review_status": "pending", "ai_observation": None,
    }
    result = _journey_collection("jumuiya_shamba_crop_journey").insert_one(document)
    document["_id"] = result.inserted_id
    return created(services.serialise(document), "Crop stage photo and observation saved.")


@shamba_bp.patch("/farms/<farm_id>/crops/<crop_id>/journey/stages/<record_id>/analysis")
@require_authenticated
@require_farm_rights_review
def save_crop_stage_analysis(farm_id, crop_id, record_id):
    """Persist a validated RevelaAI vision observation against its source photo."""
    user_id = str(current_user_id())
    _journey_crop_or_404(user_id, farm_id, crop_id)
    try:
        target_id = ObjectId(str(record_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid crop-stage record identifier.", 400, "crop_stage_record_id_invalid")
    data = body()
    analysis = data.get("analysis")
    if not isinstance(analysis, dict):
        raise APIError("A structured image analysis is required.", 422, "crop_stage_analysis_invalid")
    analysis_type = str(data.get("analysis_type") or "crop_stage").strip().lower()
    if analysis_type != "crop_stage":
        raise APIError("Unsupported crop analysis type.", 422, "crop_stage_analysis_type_invalid")
    summary = str(analysis.get("summary") or data.get("summary") or "").strip()[:4000]
    if not summary:
        raise APIError("The AI analysis did not contain a usable observation.", 422, "crop_stage_analysis_empty")
    safe_analysis = {
        "diagnostic_type": analysis_type,
        "summary": summary,
        "observations": [str(x)[:500] for x in analysis.get("observations", [])[:20] if isinstance(x, (str, int, float))] if isinstance(analysis.get("observations"), list) else [],
        "visible_stage": str(analysis.get("visible_stage") or "")[:160],
        "visible_stress": [str(x)[:400] for x in analysis.get("visible_stress", [])[:12] if isinstance(x, (str, int, float))] if isinstance(analysis.get("visible_stress"), list) else [],
        "confidence": analysis.get("confidence") if isinstance(analysis.get("confidence"), dict) else {},
        "recommendations": [str(x)[:500] for x in analysis.get("recommendations", [])[:12] if isinstance(x, (str, int, float))] if isinstance(analysis.get("recommendations"), list) else [],
        "limitations": [str(x)[:500] for x in analysis.get("limitations", [])[:12] if isinstance(x, (str, int, float))] if isinstance(analysis.get("limitations"), list) else [],
    }
    now = datetime.now(timezone.utc)
    updated = _journey_collection("jumuiya_shamba_crop_journey").find_one_and_update(
        {"_id": target_id, "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id)},
        {"$set": {"ai_review_status": "completed", "ai_analysis_type": analysis_type,
                  "ai_observation": safe_analysis, "ai_provider": str(data.get("provider") or "RevelaAI")[:80],
                  "ai_model": str(data.get("model") or "")[:120], "ai_analyzed_at": now,
                  "updated_at": now}},
        return_document=True,
    )
    if not updated:
        raise APIError("Crop-stage record not found.", 404, "crop_stage_record_not_found")
    return ok(services.serialise(updated), "RevelaAI crop-stage analysis saved to farm history.")


@shamba_bp.get("/farms/<farm_id>/crops/<crop_id>/journey/photos/<file_id>")
@require_authenticated
@require_farm_rights_review
def get_crop_stage_photo(farm_id, crop_id, file_id):
    user_id = str(current_user_id())
    _journey_crop_or_404(user_id, farm_id, crop_id)
    try:
        target_id = ObjectId(str(file_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid crop photo identifier.", 400, "crop_photo_id_invalid")
    metadata = get_db()[f"{CROP_JOURNEY_BUCKET}.files"].find_one({
        "_id": target_id, "metadata.owner_user_id": user_id,
        "metadata.farm_id": str(farm_id), "metadata.crop_id": str(crop_id),
        "metadata.purpose": "shamba_crop_stage",
    })
    if not metadata:
        raise APIError("Crop photo not found.", 404, "crop_photo_not_found")
    stream = GridFSBucket(get_db(), bucket_name=CROP_JOURNEY_BUCKET).open_download_stream(target_id)
    content_type = (metadata.get("metadata") or {}).get("content_type") or "application/octet-stream"
    return send_file(BytesIO(stream.read()), mimetype=content_type, as_attachment=False,
                     download_name=secure_filename(metadata.get("filename") or "crop-stage-photo"), max_age=0)


@shamba_bp.post("/farms/<farm_id>/crops/<crop_id>/journey/tasks")
@require_authenticated
@require_farm_rights_review
def create_crop_task(farm_id, crop_id):
    user_id = str(current_user_id())
    crop = _journey_crop_or_404(user_id, farm_id, crop_id)
    data = body()
    title = str(data.get("title") or "").strip()[:160]
    stage = str(data.get("stage") or "").strip().lower()
    if not title:
        raise APIError("Task title is required.", 422, "crop_task_title_required")
    if stage and stage not in CROP_JOURNEY_STAGES:
        raise APIError("Select a valid crop stage.", 422, "crop_stage_invalid")
    due_date = str(data.get("due_date") or "").strip()
    if due_date:
        try:
            datetime.fromisoformat(due_date.replace("Z", "+00:00"))
        except ValueError:
            raise APIError("Enter a valid task due date.", 422, "crop_task_date_invalid")
    priority = str(data.get("priority") or "normal").lower()
    if priority not in {"low", "normal", "high", "urgent"}:
        priority = "normal"
    now = datetime.now(timezone.utc)
    calendar_event_id = None
    if due_date:
        # Shamba task dates are interpreted in East Africa Time (Kenya).
        start_at = datetime.fromisoformat(due_date + "T08:00:00+03:00").astimezone(timezone.utc)
        end_at = start_at.replace(minute=30)
        calendar_event = {
            "user_id": user_id, "title": title, "description": str(data.get("description") or "").strip()[:1200],
            "category": "shamba", "start_at": start_at, "end_at": end_at,
            "all_day": False, "location": str(data.get("farm_location") or "")[:240],
            "reminder_minutes": 60, "status": "scheduled", "created_at": now, "updated_at": now,
        }
        calendar_event_id = str(collection("jumuiya_calendar_events").insert_one(calendar_event).inserted_id)
    document = {
        "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id),
        "crop_name": crop.get("name") or crop.get("crop_name") or "Crop",
        "title": title, "stage": stage, "description": str(data.get("description") or "").strip()[:1200],
        "due_date": due_date or None, "priority": priority, "status": "pending",
        "calendar_event_id": calendar_event_id,
        "created_at": now, "updated_at": now,
    }
    result = _journey_collection("jumuiya_shamba_crop_tasks").insert_one(document)
    document["_id"] = result.inserted_id
    return created(services.serialise(document), "Crop task saved.")


@shamba_bp.patch("/farms/<farm_id>/crops/<crop_id>/journey/tasks/<task_id>")
@require_authenticated
@require_farm_rights_review
def update_crop_task(farm_id, crop_id, task_id):
    user_id = str(current_user_id())
    _journey_crop_or_404(user_id, farm_id, crop_id)
    try:
        target_id = ObjectId(str(task_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid task identifier.", 400, "crop_task_id_invalid")
    data = body()
    status = str(data.get("status") or "").strip().lower()
    if status not in CROP_TASK_STATUSES:
        raise APIError("Select a valid task status.", 422, "crop_task_status_invalid")
    updated = _journey_collection("jumuiya_shamba_crop_tasks").find_one_and_update(
        {"_id": target_id, "owner_user_id": user_id, "farm_id": str(farm_id), "crop_id": str(crop_id)},
        {"$set": {"status": status, "updated_at": datetime.now(timezone.utc)}},
        return_document=True,
    )
    if not updated:
        raise APIError("Crop task not found.", 404, "crop_task_not_found")
    calendar_event_id = updated.get("calendar_event_id")
    if calendar_event_id:
        try:
            event_id = ObjectId(str(calendar_event_id))
            collection("jumuiya_calendar_events").update_one(
                {"_id": event_id, "user_id": user_id},
                {"$set": {"status": "completed" if status == "completed" else "cancelled" if status == "cancelled" else "scheduled",
                          "updated_at": datetime.now(timezone.utc)}},
            )
        except (InvalidId, TypeError, ValueError):
            pass
    return ok(services.serialise(updated), "Crop task status updated.")



# ============================================================
# HELPERS
# ============================================================

def body():
    """
    Read and validate a required JSON request body.
    """

    data = request.get_json(
        silent=True
    )

    if not isinstance(data, dict):
        raise APIError(
            "JSON request body is required.",
            400,
            "invalid_json",
        )

    return data


def optional_json_body():
    """
    Read an optional JSON request body.
    """

    data = request.get_json(
        silent=True
    )

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise APIError(
            "JSON request body must be an object.",
            400,
            "invalid_json",
        )

    return data


def validate(fn, data):
    """
    Run a Shamba schema validator and convert validation
    errors into the application's standard API error.
    """

    try:
        return fn(data)

    except ValueError as exc:
        raise APIError(
            str(exc),
            422,
            "validation_error",
        )


def text_value(
    data: dict,
    key: str,
    required: bool = False,
    maximum: int = 300,
) -> str:
    """
    Validate a simple text field used by intelligence
    endpoints.
    """

    value = data.get(key, "")

    if value is None:
        value = ""

    if not isinstance(value, str):
        raise APIError(
            f"{key} must be text.",
            422,
            "validation_error",
        )

    value = value.strip()

    if required and not value:
        raise APIError(
            f"{key} is required.",
            422,
            "validation_error",
        )

    if len(value) > maximum:
        raise APIError(
            f"{key} is too long.",
            422,
            "validation_error",
        )

    return value


def number_value(
    data: dict,
    key: str,
    required: bool = False,
    minimum: float | None = None,
) -> float | None:
    """
    Validate numeric values for GPS/location payloads.
    """

    value = data.get(key)

    if value in (None, ""):
        if required:
            raise APIError(
                f"{key} is required.",
                422,
                "validation_error",
            )

        return None

    try:
        value = float(value)
    except (TypeError, ValueError):
        raise APIError(
            f"{key} must be a number.",
            422,
            "validation_error",
        )

    if minimum is not None and value < minimum:
        raise APIError(
            f"{key} must be at least {minimum}.",
            422,
            "validation_error",
        )

    return value


# ============================================================
# HEALTH
# ============================================================

@shamba_bp.get("/health")
def health():
    """Report Shamba availability together with shared MongoDB dependency evidence."""
    dependency = database_health()
    return ok({
        "hub": "shamba",
        "status": dependency["status"],
        "mongo_connected": dependency["mongo_connected"],
        "dependencies": {"shared_mongodb": dependency},
        "version": "2.0",
        "intelligence": "enabled",
    })


# ============================================================
# FARMER PROFILE
# ============================================================

@shamba_bp.get("/farmer")
@require_authenticated
def get_farmer():
    return ok(services.get_farmer(current_user_id()))



# Farm-owned media uses the same Cloudinary object-storage pipeline as Community Hub.
SHAMBA_RECORD_MEDIA_COLLECTION = "jumuiya_shamba_record_media"
SHAMBA_RECORD_MEDIA_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
SHAMBA_RECORD_MEDIA_DOCUMENT_EXTENSIONS = {".pdf"}
SHAMBA_RECORD_MEDIA_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
SHAMBA_RECORD_MEDIA_MAX_BYTES = 25 * 1024 * 1024
SHAMBA_RECORD_MEDIA_VIDEO_MAX_BYTES = 50 * 1024 * 1024


def _configure_shamba_cloudinary():
    cloudinary_url = os.getenv("CLOUDINARY_URL", "").strip()
    if cloudinary_url:
        cloudinary.config(secure=True)
        return
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME", "").strip()
    api_key = os.getenv("CLOUDINARY_API_KEY", "").strip()
    api_secret = os.getenv("CLOUDINARY_API_SECRET", "").strip()
    if not all((cloud_name, api_key, api_secret)):
        raise APIError("Shamba media storage is not configured. Configure the existing Community Cloudinary credentials.", 503, "media_storage_not_configured")
    cloudinary.config(cloud_name=cloud_name, api_key=api_key, api_secret=api_secret, secure=True)


def _shamba_media_target(user_id, farm_id, entity_type, entity_id):
    if entity_type == "crop":
        return _journey_crop_or_404(user_id, farm_id, entity_id)
    collection_name = {"animal": "jumuiya_shamba_animals", "livestock": "jumuiya_shamba_livestock"}.get(entity_type)
    if not collection_name:
        raise APIError("Media target must be a crop, animal or livestock group.", 422, "shamba_media_target_invalid")
    try:
        target_id = ObjectId(str(entity_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid farm record identifier.", 400, "shamba_media_target_id_invalid")
    target = collection(collection_name).find_one({
        "_id": target_id, "owner_user_id": str(user_id), "farm_id": str(farm_id),
        "status": {"$ne": "deleted"},
    })
    if not target:
        raise APIError("Farm record not found.", 404, "shamba_media_target_not_found")
    return target


def _shamba_media_delivery_url(document):
    """Build a signed delivery URL for authenticated assets; retain legacy URLs."""
    public_id = str(document.get("public_id") or "")
    delivery_type = str(document.get("delivery_type") or "upload")
    resource_type = str(document.get("resource_type") or document.get("kind") or "image")
    if public_id and delivery_type == "authenticated":
        _configure_shamba_cloudinary()
        signed_url, _ = cloudinary.utils.cloudinary_url(
            public_id,
            resource_type=resource_type,
            type="authenticated",
            secure=True,
            sign_url=True,
        )
        return signed_url
    return str(document.get("secure_url") or "")


def _shamba_media_response(document):
    delivery_type = str(document.get("delivery_type") or "upload")
    return {
        "file_id": str(document["_id"]),
        "filename": document.get("file_name", "Farm attachment"),
        "content_type": document.get("mime_type", ""),
        "media_kind": document.get("kind", "image"),
        "size": int(document.get("size_bytes", 0) or 0),
        "url": _shamba_media_delivery_url(document),
        "visibility": "private" if delivery_type == "authenticated" else "legacy_public_delivery",
        "uploaded_at": document.get("created_at").isoformat() if isinstance(document.get("created_at"), datetime) else None,
    }


@shamba_bp.post("/operations/farms/<farm_id>/media/<entity_type>/<entity_id>")
@require_authenticated
@require_farm_rights_review
def upload_shamba_record_media(farm_id, entity_type, entity_id):
    user_id = str(current_user_id())
    _shamba_media_target(user_id, farm_id, entity_type, entity_id)
    upload = request.files.get("file")
    if not upload or not upload.filename:
        raise APIError("Choose a photo or supporting document.", 400, "shamba_media_file_required")
    file_name = Path(upload.filename.replace("\\", "/")).name[:180]
    extension = Path(file_name).suffix.lower()
    if extension in SHAMBA_RECORD_MEDIA_IMAGE_EXTENSIONS:
        kind, resource_type = "image", "image"
        max_bytes = 12 * 1024 * 1024
    elif extension in SHAMBA_RECORD_MEDIA_VIDEO_EXTENSIONS:
        kind, resource_type = "video", "video"
        max_bytes = SHAMBA_RECORD_MEDIA_VIDEO_MAX_BYTES
    elif extension in SHAMBA_RECORD_MEDIA_DOCUMENT_EXTENSIONS:
        kind, resource_type = "document", "raw"
        max_bytes = 25 * 1024 * 1024
    else:
        raise APIError("Supported Shamba files are JPG, PNG, WebP, GIF, MP4, MOV, M4V, WebM and PDF.", 422, "unsupported_media_type")
    if request.content_length and request.content_length > max_bytes + 1024 * 1024:
        raise APIError("The uploaded file is too large.", 413, "media_file_too_large")
    _configure_shamba_cloudinary()
    temp_path = None
    cloud_public_id = None
    try:
        with tempfile.NamedTemporaryFile(prefix="shamba-media-", suffix=extension, delete=False) as temporary:
            temp_path = temporary.name
            total_bytes = 0
            while True:
                chunk = upload.stream.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise APIError("The uploaded file exceeds the allowed size.", 413, "media_file_too_large")
                temporary.write(chunk)
        if not total_bytes:
            raise APIError("The uploaded file is empty.", 422, "empty_media_file")
        if kind == "image":
            try:
                with Image.open(temp_path) as image:
                    detected = str(image.format or "").upper()
                    permitted = {"JPEG": {".jpg", ".jpeg"}, "PNG": {".png"}, "WEBP": {".webp"}, "GIF": {".gif"}}
                    if extension not in permitted.get(detected, set()):
                        raise APIError("Image content does not match its file extension.", 422, "invalid_image_format")
                    image.verify()
            except APIError:
                raise
            except (UnidentifiedImageError, OSError, ValueError):
                raise APIError("The uploaded image is invalid.", 422, "invalid_image_file")
        elif kind in {"video", "document"}:
            if not validate_shamba_media_signature(temp_path, extension, kind):
                if kind == "video":
                    raise APIError("The uploaded video content does not match its file extension.", 422, "invalid_video_file")
                raise APIError("The selected file is not a valid PDF document.", 422, "invalid_pdf_file")
        cloud_result = uploader.upload(
            temp_path, resource_type=resource_type, type="authenticated",
            folder="revelacode/shamba", public_id=uuid4().hex,
            overwrite=False, unique_filename=False, use_filename=False,
        )
        secure_url = str(cloud_result.get("secure_url") or "")
        cloud_public_id = cloud_result.get("public_id")
        if not secure_url.startswith("https://") or not cloud_public_id:
            raise APIError("The media provider returned an invalid upload result.", 502, "media_storage_invalid_response")
        document = {
            "uploaded_by_user_id": user_id, "farm_id": str(farm_id),
            "entity_type": entity_type, "entity_id": str(entity_id),
            "file_name": file_name, "kind": kind, "mime_type": str(upload.mimetype or ""),
            "format": str(cloud_result.get("format") or extension.lstrip(".")),
            "size_bytes": int(cloud_result.get("bytes") or total_bytes),
            "secure_url": secure_url, "public_id": cloud_public_id,
            "resource_type": resource_type, "delivery_type": "authenticated",
            "visibility": "private",
            "created_at": datetime.now(timezone.utc),
        }
        inserted = collection(SHAMBA_RECORD_MEDIA_COLLECTION).insert_one(document)
        document["_id"] = inserted.inserted_id
        return created(_shamba_media_response(document), "Farm record attachment uploaded to private Shamba media storage.")
    except APIError:
        raise
    except Exception as exc:
        if cloud_public_id:
            try:
                uploader.destroy(cloud_public_id, resource_type=resource_type, invalidate=True)
            except Exception:
                pass
        raise APIError("Shamba media upload failed. Check Cloudinary configuration and try again.", 502, "media_upload_failed") from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass




@shamba_bp.post("/operations/farms/<farm_id>/media/<file_id>/share-to-community")
@require_authenticated
@require_farm_rights_review
def share_shamba_media_to_community(farm_id, file_id):
    """Publish a farmer-approved Shamba image/video through Community Hub."""
    user_id = str(current_user_id())
    try:
        media_id = ObjectId(str(file_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid farm attachment identifier.", 400, "shamba_media_id_invalid")

    media_collection = collection(SHAMBA_RECORD_MEDIA_COLLECTION)
    media = media_collection.find_one({
        "_id": media_id,
        "uploaded_by_user_id": user_id,
        "farm_id": str(farm_id),
        "kind": {"$in": ["image", "video"]},
    })
    if not media:
        raise APIError("Photo or video not found in this farm.", 404, "shamba_media_not_found")

    data = body()
    caption = str(data.get("caption") or "").strip()
    if not caption:
        raise APIError("Write a caption before publishing this farm media.", 422, "community_caption_required")
    if len(caption) > 10000:
        raise APIError("The caption is too long.", 422, "community_caption_too_long")

    if media.get("community_post_id"):
        raise APIError(
            "This farm attachment has already been published to Community Hub.",
            409,
            "shamba_media_already_shared",
        )
    if media.get("community_publish_token"):
        raise APIError(
            "This farm attachment is already being published. Check Community Hub before retrying.",
            409,
            "shamba_media_publish_in_progress",
        )

    public_id = str(media.get("public_id") or "")
    secure_url = _shamba_media_delivery_url(media)
    resource_type = str(media.get("resource_type") or media.get("kind") or "")
    if not public_id or not secure_url.startswith("https://") or resource_type not in {"image", "video"}:
        raise APIError("The farm attachment is missing a valid Cloudinary media reference.", 422, "shamba_media_reference_invalid")

    entity_type = str(media.get("entity_type") or "")
    entity_id = str(media.get("entity_id") or "")
    entity = _shamba_media_target(user_id, farm_id, entity_type, entity_id)
    record_name = str(entity.get("name") or entity.get("animal_tag") or entity.get("crop_name") or entity.get("category") or "Farm record")
    title = str(data.get("title") or f"{record_name} · Farm update").strip()[:200]

    # Atomic claim prevents two simultaneous taps/retries from creating duplicate posts.
    publish_token = uuid4().hex
    claim = media_collection.update_one(
        {
            "_id": media_id,
            "uploaded_by_user_id": user_id,
            "farm_id": str(farm_id),
            "community_post_id": {"$exists": False},
            "community_publish_token": {"$exists": False},
        },
        {"$set": {
            "community_publish_token": publish_token,
            "community_publish_started_at": datetime.now(timezone.utc),
        }},
    )
    if getattr(claim, "matched_count", 0) != 1:
        latest = media_collection.find_one({"_id": media_id}, {"community_post_id": 1})
        if latest and latest.get("community_post_id"):
            raise APIError("This farm attachment has already been published to Community Hub.", 409, "shamba_media_already_shared")
        raise APIError("This farm attachment is already being published. Please check Community Hub before retrying.", 409, "shamba_media_publish_in_progress")

    community_media_collection = collection("jumuiya_community_media")
    community_media = community_media_collection.find_one({
        "uploaded_by_user_id": user_id,
        "source_shamba_media_id": str(media_id),
    })
    inserted_community_media = False
    post_created = False
    try:
        if not community_media:
            community_document = {
                "uploaded_by_user_id": user_id,
                "file_name": str(media.get("file_name") or "Shamba farm media")[:180],
                "kind": str(media.get("kind")),
                "mime_type": str(media.get("mime_type") or ""),
                "format": str(media.get("format") or ""),
                "size_bytes": int(media.get("size_bytes") or 0),
                "secure_url": secure_url,
                "public_id": public_id,
                "resource_type": resource_type,
                "delivery_type": str(media.get("delivery_type") or "upload"),
                "created_at": datetime.now(timezone.utc),
                "source_shamba_media_id": str(media_id),
                "source_farm_id": str(farm_id),
                "source_entity_type": entity_type,
                "source_entity_id": entity_id,
            }
            inserted = community_media_collection.insert_one(community_document)
            community_document["_id"] = inserted.inserted_id
            community_media = community_document
            inserted_community_media = True
        else:
            # Refresh the signed URL so a previously created Community media
            # reference follows the current Shamba delivery policy.
            community_media_collection.update_one(
                {"_id": community_media["_id"], "uploaded_by_user_id": user_id},
                {"$set": {
                    "secure_url": secure_url,
                    "delivery_type": str(media.get("delivery_type") or "upload"),
                }},
            )
            community_media["secure_url"] = secure_url

        from backend.jumuiya.community import schemas as community_schemas
        from backend.jumuiya.community import services as community_services

        post_payload = community_schemas.create_post_payload({
            "title": title or "Farm update",
            "body": caption,
            "hub": "community",
            "category": "agriculture",
            "tags": ["Shamba", "Agriculture"],
            "visibility": "public",
            "source": {"hub": "shamba", "entity_type": "farm", "entity_id": str(farm_id)},
            "attachments": [{"media_id": str(community_media["_id"])}],
        })
        post = community_services.create_post(user_id, post_payload)
        post_created = True
        post_id = str(post.get("id") or post.get("_id") or "")
        if not post_id:
            raise APIError("Community Hub did not return a post identifier.", 502, "community_post_id_missing")

        saved = media_collection.update_one(
            {
                "_id": media_id,
                "uploaded_by_user_id": user_id,
                "farm_id": str(farm_id),
                "community_publish_token": publish_token,
            },
            {"$set": {
                "community_post_id": post_id,
                "community_media_id": str(community_media["_id"]),
                "community_shared_at": datetime.now(timezone.utc),
            }, "$unset": {
                "community_publish_token": "",
                "community_publish_started_at": "",
            }},
        )
        if getattr(saved, "matched_count", 0) != 1:
            # Keep the publish claim and Community media: the post already exists.
            # This blocks retries from creating a duplicate while reconciliation occurs.
            raise APIError("The Community post was created, but its farm backlink needs reconciliation. Do not retry this share.", 502, "shamba_community_backlink_pending")

        return created({
            "post": post,
            "community_post_id": post_id,
            "farm_media_id": str(media_id),
            "source_farm_id": str(farm_id),
            "source_entity_type": entity_type,
            "source_entity_id": entity_id,
        }, "Farm media published to Community Hub.")
    except APIError:
        if not post_created:
            if inserted_community_media:
                community_media_collection.delete_one({
                    "_id": community_media["_id"],
                    "uploaded_by_user_id": user_id,
                })
            media_collection.update_one(
                {"_id": media_id, "community_publish_token": publish_token},
                {"$unset": {"community_publish_token": "", "community_publish_started_at": ""}},
            )
        raise
    except Exception as exc:
        if not post_created:
            if inserted_community_media:
                community_media_collection.delete_one({
                    "_id": community_media["_id"],
                    "uploaded_by_user_id": user_id,
                })
            media_collection.update_one(
                {"_id": media_id, "community_publish_token": publish_token},
                {"$unset": {"community_publish_token": "", "community_publish_started_at": ""}},
            )
        raise APIError("Unable to publish this farm media to Community Hub.", 502, "shamba_community_publish_failed") from exc


@shamba_bp.get("/operations/farms/<farm_id>/media/<entity_type>/<entity_id>")
@require_authenticated
@require_farm_rights_review
def list_shamba_record_media(farm_id, entity_type, entity_id):
    user_id = str(current_user_id())
    _shamba_media_target(user_id, farm_id, entity_type, entity_id)
    items = list(collection(SHAMBA_RECORD_MEDIA_COLLECTION).find({
        "uploaded_by_user_id": user_id, "farm_id": str(farm_id),
        "entity_type": entity_type, "entity_id": str(entity_id),
    }).sort("created_at", -1).limit(40))
    return ok([_shamba_media_response(item) for item in items])



@shamba_bp.get("/operations/farms/<farm_id>/media/<file_id>/reju-download")
@require_authenticated
@require_farm_rights_review
def download_shamba_media_with_reju_watermark(farm_id, file_id):
    """Return a Cloudinary delivery URL branded with the ReJu watermark."""
    user_id = str(current_user_id())
    try:
        media_id = ObjectId(str(file_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid attachment identifier.", 400, "shamba_media_id_invalid")
    item = collection(SHAMBA_RECORD_MEDIA_COLLECTION).find_one({
        "_id": media_id, "uploaded_by_user_id": user_id,
        "farm_id": str(farm_id), "kind": {"$in": ["image", "video"]},
    })
    if not item:
        raise APIError("Photo or video not found in this farm.", 404, "shamba_media_not_found")
    _configure_shamba_cloudinary()
    resource_type = str(item.get("resource_type") or item.get("kind") or "image")
    public_id = str(item.get("public_id") or "")
    if not public_id:
        raise APIError("Media provider reference is missing.", 422, "shamba_media_reference_missing")
    try:
        branded_url, _ = cloudinary.utils.cloudinary_url(
            public_id,
            resource_type=resource_type,
            type=str(item.get("delivery_type") or "upload"),
            secure=True,
            sign_url=True,
            transformation=[
                {"overlay": "text:Arial_44_bold:ReJu", "gravity": "south_east",
                 "x": 28, "y": 24, "color": "#FFFFFF", "opacity": 78,
                 "background": "black"},
                {"flags": "attachment"},
            ],
        )
    except Exception as exc:
        raise APIError("Unable to prepare the ReJu-branded media download.", 502, "reju_watermark_failed") from exc
    if not str(branded_url).startswith("https://"):
        raise APIError("Media provider returned an invalid download URL.", 502, "reju_watermark_invalid_url")
    return ok({"download_url": branded_url, "watermark": "ReJu", "file_name": item.get("file_name", "ReJu-farm-media")})
 
@shamba_bp.get("/operations/farms/<farm_id>/media/<file_id>")
@require_authenticated
@require_farm_rights_review
def download_shamba_record_media(farm_id, file_id):
    user_id = str(current_user_id())
    try:
        media_id = ObjectId(str(file_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid attachment identifier.", 400, "shamba_media_id_invalid")
    item = collection(SHAMBA_RECORD_MEDIA_COLLECTION).find_one({
        "_id": media_id, "uploaded_by_user_id": user_id,
        "farm_id": str(farm_id),
    })
    if not item:
        raise APIError("Attachment not found in this farm.", 404, "shamba_media_not_found")
    return ok(_shamba_media_response(item))


@shamba_bp.post("/farmer/evidence")
@require_authenticated
def upload_farmer_evidence():
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        raise APIError("Choose a crop or farm photo/document to upload.", 400, "evidence_file_required")

    filename = secure_filename(uploaded.filename)
    extension = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    allowed = FARMER_EVIDENCE_TYPES.get(extension)
    if not allowed:
        raise APIError("Evidence must be a JPG, PNG or PDF file.", 415, "evidence_type_not_supported")

    content = uploaded.stream.read(FARMER_EVIDENCE_MAX_BYTES + 1)
    if not content:
        raise APIError("The selected evidence file is empty.", 400, "evidence_file_empty")
    if len(content) > FARMER_EVIDENCE_MAX_BYTES:
        raise APIError("Evidence files must be 8 MB or smaller.", 413, "evidence_file_too_large")
    content_type, signature = allowed
    if not content.startswith(signature):
        raise APIError("The file content does not match its selected file type.", 415, "evidence_file_invalid")

    bucket = GridFSBucket(get_db(), bucket_name=FARMER_EVIDENCE_BUCKET)
    file_id = bucket.upload_from_stream(
        filename,
        BytesIO(content),
        metadata={
            "owner_user_id": str(current_user_id()),
            "content_type": content_type,
            "purpose": "shamba_farmer_verification",
        },
    )
    return created({
        "file_id": str(file_id),
        "filename": filename,
        "content_type": content_type,
        "size": len(content),
    }, "Farmer evidence uploaded securely.")


@shamba_bp.get("/farmer/evidence/<file_id>")
@require_authenticated
@require_roles("admin", "platform_admin", "super_admin", "revelacode_admin")
def download_farmer_evidence(file_id):
    try:
        target_id = ObjectId(str(file_id))
    except (InvalidId, TypeError, ValueError):
        raise APIError("Invalid evidence identifier.", 400, "invalid_evidence_id")

    files = get_db()[f"{FARMER_EVIDENCE_BUCKET}.files"]
    metadata = files.find_one({"_id": target_id})
    if not metadata:
        raise APIError("Evidence file not found.", 404, "evidence_not_found")

    bucket = GridFSBucket(get_db(), bucket_name=FARMER_EVIDENCE_BUCKET)
    stream = bucket.open_download_stream(target_id)
    content_type = (metadata.get("metadata") or {}).get("content_type") or "application/octet-stream"
    filename = secure_filename(metadata.get("filename") or "farmer-evidence")
    return send_file(
        BytesIO(stream.read()),
        mimetype=content_type,
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )


@shamba_bp.post("/farmer")
@require_authenticated
def save_farmer():
    payload = validate(schemas.farmer_payload, body())
    if payload.get("intent") == "submit":
        try:
            evidence_id = ObjectId(payload.get("crop_evidence_file_id") or "")
        except (InvalidId, TypeError, ValueError):
            raise APIError("Upload crop or farm evidence before submitting for verification.", 422, "farmer_evidence_required")
        evidence = get_db()[f"{FARMER_EVIDENCE_BUCKET}.files"].find_one({
            "_id": evidence_id,
            "metadata.owner_user_id": str(current_user_id()),
            "metadata.purpose": "shamba_farmer_verification",
        })
        if not evidence:
            raise APIError("The uploaded evidence could not be verified. Please upload it again.", 422, "farmer_evidence_invalid")
        payload["crop_evidence_filename"] = evidence.get("filename", "")
        payload["crop_evidence_content_type"] = (evidence.get("metadata") or {}).get("content_type", "")
        payload["crop_evidence_size"] = evidence.get("length", 0)
        payload["crop_evidence_uploaded_at"] = evidence.get("uploadDate")
    profile = services.create_or_update_farmer(current_user_id(), payload)
    message = (
        "Farmer profile draft saved."
        if payload.get("intent") == "draft"
        else "Farmer profile submitted for administrator review."
    )
    return ok(profile, message)


@shamba_bp.get("/farmer/verification-queue")
@require_authenticated
@require_roles("admin", "platform_admin", "super_admin", "revelacode_admin")
def farmer_verification_queue():
    return ok({"items": services.list_farmer_verification_queue()})


@shamba_bp.post("/farmer/<farmer_id>/review")
@require_authenticated
@require_roles("admin", "platform_admin", "super_admin", "revelacode_admin")
def review_farmer_profile(farmer_id):
    payload = validate(schemas.farmer_review_payload, body())
    result = services.review_farmer_profile(
        farmer_id,
        current_user_id(),
        payload,
    )
    return ok(result, "Farmer profile review decision saved.")


@shamba_bp.get("/farms")
@require_authenticated
def get_farms():
    return ok(
        services.list_farms(
            current_user_id()
        )
    )


@shamba_bp.post("/farms")
@require_authenticated
def add_farm():
    payload = validate(
        schemas.farm_payload,
        body(),
    )

    return created(
        services.create_farm(
            current_user_id(),
            payload,
        ),
        "Farm created.",
    )


@shamba_bp.get("/farms/<farm_id>")
@require_authenticated
def get_farm(farm_id):
    return ok(
        services.get_farm(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.put("/farms/<farm_id>")
@require_authenticated
def edit_farm(farm_id):
    payload = validate(
        schemas.farm_payload,
        body(),
    )

    return ok(
        services.update_farm(
            current_user_id(),
            farm_id,
            payload,
        ),
        "Farm updated.",
    )


@shamba_bp.delete("/farms/<farm_id>")
@require_authenticated
def remove_farm(farm_id):
    return ok(
        services.delete_farm(
            current_user_id(),
            farm_id,
        ),
        "Farm removed.",
    )


# ============================================================
# FARM LOCATION
# ============================================================

@shamba_bp.put(
    "/farms/<farm_id>/location"
)
@require_authenticated
def update_farm_location(farm_id):
    """
    Save the farmer's best available GPS coordinate.

    Expected body:

    {
        "latitude": -4.0435,
        "longitude": 39.6682,
        "accuracy": 8.4,
        "source": "browser_gps",
        "county": "Mombasa",
        "town": "Mombasa",
        "location": "Mombasa"
    }
    """

    data = body()

    latitude = number_value(
        data,
        "latitude",
        required=True,
    )

    longitude = number_value(
        data,
        "longitude",
        required=True,
    )

    accuracy = number_value(
        data,
        "accuracy",
        required=False,
        minimum=0,
    )

    source = text_value(
        data,
        "source",
        required=False,
        maximum=60,
    ) or "browser_gps"

    county = text_value(
        data,
        "county",
        required=False,
        maximum=100,
    )

    town = text_value(
        data,
        "town",
        required=False,
        maximum=100,
    )

    location = text_value(
        data,
        "location",
        required=False,
        maximum=200,
    )

    return ok(
        services.update_farm_location(
            current_user_id(),
            farm_id,
            latitude=latitude,
            longitude=longitude,
            accuracy=accuracy,
            source=source,
            county=county or None,
            town=town or None,
            location=location or None,
        ),
        "Farm location updated.",
    )


# ============================================================
# CROPS
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/crops"
)
@require_authenticated
@require_farm_rights_review
def get_crops(farm_id):
    return ok(
        services.list_crops(
            current_user_id(),
            farm_id,
            request.args.get("status"),
        )
    )


@shamba_bp.post(
    "/farms/<farm_id>/crops"
)
@require_authenticated
@require_farm_rights_review
def add_crop(farm_id):
    payload = validate(
        schemas.crop_payload,
        body(),
    )

    return created(
        services.create_crop(
            current_user_id(),
            farm_id,
            payload,
        ),
        "Crop added.",
    )


# ============================================================
# SOIL pH TESTS
# ============================================================

@shamba_bp.get("/farms/<farm_id>/soil-tests")
@require_authenticated
@require_farm_rights_review
def get_soil_tests(farm_id):
    return ok(services.list_soil_tests(current_user_id(), farm_id))


@shamba_bp.post("/farms/<farm_id>/soil-tests")
@require_authenticated
@require_farm_rights_review
def add_soil_test(farm_id):
    payload = validate(schemas.soil_test_payload, body())
    return created(
        services.create_soil_test(current_user_id(), farm_id, payload),
        "Soil pH test saved.",
    )


# ============================================================
# FARM ACTIVITIES
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/activities"
)
@require_authenticated
def get_activities(farm_id):
    return ok(
        services.list_activities(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.post(
    "/farms/<farm_id>/activities"
)
@require_authenticated
@require_farm_rights_review
def add_activity(farm_id):
    payload = validate(
        schemas.activity_payload,
        body(),
    )

    return created(
        services.create_activity(
            current_user_id(),
            farm_id,
            payload,
        ),
        "Farm activity recorded.",
    )


# ============================================================
# HARVESTS
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/harvests"
)
@require_authenticated
def get_harvests(farm_id):
    return ok(
        services.list_harvests(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.post(
    "/farms/<farm_id>/harvests"
)
@require_authenticated
@require_farm_rights_review
def add_harvest(farm_id):
    payload = validate(
        schemas.harvest_payload,
        body(),
    )

    return created(
        services.create_harvest(
            current_user_id(),
            farm_id,
            payload,
        ),
        "Harvest recorded.",
    )


# ============================================================
# FARM INTELLIGENCE
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/insights"
)
@require_authenticated
@require_farm_rights_review
@require_revenue_entitlement("shamba", "advanced_analytics")
def get_farm_insights(farm_id):
    """
    Return the current farm intelligence snapshot.

    This generates a fresh snapshot and persists it.
    """

    return ok(
        services.generate_farm_insight(
            current_user_id(),
            farm_id,
            persist=True,
        )
    )


@shamba_bp.post(
    "/farms/<farm_id>/insights/refresh"
)
@require_authenticated
@require_farm_rights_review
@require_revenue_entitlement("shamba", "advanced_analytics")
def refresh_farm_insights(farm_id):
    """
    Explicitly refresh farm intelligence.

    Useful after:
        - adding crops
        - changing farm data
        - recording activities
        - recording harvests
        - syncing weather
        - syncing market data
    """

    return ok(
        services.refresh_farm_intelligence(
            current_user_id(),
            farm_id,
        ),
        "Farm intelligence refreshed.",
    )


# ============================================================
# FARM RECOMMENDATIONS
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/recommendations"
)
@require_authenticated
@require_farm_rights_review
@require_revenue_entitlement("shamba", "advanced_analytics")
def get_recommendations(farm_id):
    """
    Return active recommendations.
    """

    return ok(
        services.list_recommendations(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.post(
    "/farms/<farm_id>/recommendations"
)
@require_authenticated
@require_farm_rights_review
def create_recommendation(farm_id):
    """
    Create a manual recommendation.

    Expected body:

    {
        "title": "Review irrigation",
        "recommendation": "Inspect the irrigation system.",
        "category": "water",
        "priority": "high",
        "confidence": 90,
        "crop_id": "optional"
    }
    """

    data = body()

    title = text_value(
        data,
        "title",
        required=True,
        maximum=200,
    )

    recommendation = text_value(
        data,
        "recommendation",
        required=True,
        maximum=2000,
    )

    category = text_value(
        data,
        "category",
        maximum=80,
    ) or "general"

    priority = text_value(
        data,
        "priority",
        maximum=30,
    ) or "normal"

    confidence = number_value(
        data,
        "confidence",
        minimum=0,
    )

    if confidence is None:
        confidence = 50

    if confidence > 100:
        raise APIError(
            "confidence cannot exceed 100.",
            422,
            "validation_error",
        )

    crop_id = data.get("crop_id")

    if crop_id is not None:
        crop_id = str(crop_id).strip()

        if not crop_id:
            crop_id = None

    return created(
        services.create_recommendation(
            current_user_id(),
            farm_id,
            title=title,
            recommendation=recommendation,
            category=category,
            priority=priority,
            confidence=confidence,
            crop_id=crop_id,
        ),
        "Farm recommendation created.",
    )


# ============================================================
# FARM ALERTS
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/alerts"
)
@require_authenticated
@require_farm_rights_review
def get_farm_alerts(farm_id):
    """
    Return active agricultural alerts.
    """

    return ok(
        services.list_alerts(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.get(
    "/farms/<farm_id>/alerts/summary"
)
@require_authenticated
@require_farm_rights_review
def get_alert_summary(farm_id):
    """
    Return active alerts plus unread count.
    """

    return ok(
        services.alerts_snapshot(
            current_user_id(),
            farm_id,
        )
    )


@shamba_bp.put(
    "/farms/<farm_id>/alerts/<alert_id>/read"
)
@require_authenticated
@require_farm_rights_review
def mark_alert_read(
    farm_id,
    alert_id,
):
    """
    Mark one farm alert as read.
    """

    return ok(
        services.mark_alert_read(
            current_user_id(),
            farm_id,
            alert_id,
        ),
        "Alert marked as read.",
    )


# ============================================================
# MARKET INTELLIGENCE
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/market"
)
@require_authenticated
def get_farm_market(farm_id):
    """
    Return market intelligence associated with the farm.
    """

    force_refresh = request.args.get("refresh", "").strip().lower() in {
        "1", "true", "yes",
    }
    return ok(
        services.get_market(
            current_user_id(),
            farm_id,
            refresh=force_refresh,
        )
    )


# ============================================================
# CROP INTELLIGENCE
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/crops/<crop_id>/analysis"
)
@require_authenticated
@require_farm_rights_review
@require_revenue_entitlement("shamba", "advanced_analytics")
def get_crop_analysis(
    farm_id,
    crop_id,
):
    """
    Return crop-specific intelligence:

        - crop profile
        - crop risk
        - yield analysis
        - financial analysis
    """

    return ok(
        services.analyze_crop(
            current_user_id(),
            farm_id,
            crop_id,
        )
    )


# ============================================================
# REVELAAI CONTEXT
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/ai-context"
)
@require_authenticated
@require_farm_rights_review
def get_ai_context(farm_id):
    """
    Return structured Shamba context for RevelaAI.

    This endpoint does not generate an AI answer.

    It supplies structured:
        - farmer data
        - farm data
        - crops
        - activities
        - harvests
        - weather
        - market
        - intelligence
    """

    user_id = str(current_user_id())
    context = services.get_ai_context(user_id, farm_id)
    context["crop_journeys"] = services.serialise_many(list(
        get_db()["jumuiya_shamba_crop_journey"].find({
            "owner_user_id": user_id, "farm_id": str(farm_id),
        }).sort("recorded_at", -1).limit(100)
    ))
    context["crop_tasks"] = services.serialise_many(list(
        get_db()["jumuiya_shamba_crop_tasks"].find({
            "owner_user_id": user_id, "farm_id": str(farm_id),
        }).sort("created_at", -1).limit(100)
    ))
    return ok(context)


# ============================================================
# FARM COMMAND CENTER
# ============================================================

@shamba_bp.get(
    "/farms/<farm_id>/command-center"
)
@require_authenticated
@require_farm_rights_review
def get_command_center(farm_id):
    """
    Complete Farm Operating System payload.

    Intended for the professional Shamba Command Center.
    """

    return ok(
        services.farm_command_center(
            current_user_id(),
            farm_id,
        )
    )


# ============================================================
# DASHBOARD
# ============================================================

@shamba_bp.get("/dashboard")
@require_authenticated
def get_dashboard():
    """
    Main Shamba Farm Command Center.

    The frontend can use this as the primary dashboard
    bootstrap endpoint.
    """

    return ok(
        services.dashboard(
            current_user_id()
        )
    )


# ============================================================
# LIVE FARM WEATHER
# ============================================================

@shamba_bp.get("/farms/<farm_id>/weather")
@require_authenticated
def get_live_farm_weather(farm_id):
    """Return live current conditions and a seven-day forecast.

    The farm is resolved through the authenticated owner's existing
    Shamba records. GPS coordinates are preferred; saved town/county
    are used for geocoding when coordinates are not available.
    """
    farm = services.get_farm(current_user_id(), farm_id)
    farmer_profile = services.get_farmer(current_user_id()) or {}
    # Farm-specific values take precedence; the authenticated farmer's
    # saved locality is a safe fallback for weather geocoding.
    farm = {**farmer_profile, **farm}
    force_refresh = request.args.get("refresh", "").strip().lower() in {
        "1", "true", "yes",
    }
    return ok(
        get_farm_weather(farm, force_refresh=force_refresh),
        "Live farm weather loaded.",
    )
