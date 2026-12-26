"""Private, quota-enforced RevelaAI cloud file storage backed by Cloudinary.

Uploads use authenticated delivery assets. No public Cloudinary URL is returned;
download links are short-lived and generated only after an owner-scoped lookup.
"""
from __future__ import annotations

import hashlib
import mimetypes
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId
from flask import jsonify, request
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.revenue import revenue_bp
from backend.revenue.subscriptions import _storage_snapshot

FILES_COLLECTION = "jumuiya_revenue_storage_files"
USAGE_COLLECTION = "jumuiya_revenue_storage_usage"
MAX_FILE_BYTES = 100 * 1024 * 1024
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".csv"}
_INDEXES_READY = False

cloudinary = None
uploader = None
utils = None


def _now():
    return datetime.now(timezone.utc)


def cloudinary_storage_configured():
    """Return whether the required Cloudinary credentials are present."""
    if os.getenv("CLOUDINARY_URL", "").strip():
        return True
    return all(os.getenv(key, "").strip() for key in (
        "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"
    ))


def _configure_cloudinary():
    global cloudinary, uploader, utils
    if not cloudinary_storage_configured():
        raise APIError("Private cloud storage is not configured.", 503, "storage_provider_not_configured")
    try:
        import cloudinary as cloudinary_module
        from cloudinary import uploader as cloudinary_uploader, utils as cloudinary_utils
    except ImportError as exc:
        raise APIError("The Cloudinary storage provider dependency is unavailable.", 503, "storage_provider_dependency_unavailable") from exc
    cloudinary = cloudinary_module
    uploader = cloudinary_uploader
    utils = cloudinary_utils
    if not os.getenv("CLOUDINARY_URL", "").strip():
        cloudinary.config(
            cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME", "").strip(),
            api_key=os.getenv("CLOUDINARY_API_KEY", "").strip(),
            api_secret=os.getenv("CLOUDINARY_API_SECRET", "").strip(),
            secure=True,
        )
    else:
        cloudinary.config(secure=True)


def _ensure_indexes():
    global _INDEXES_READY
    if _INDEXES_READY:
        return
    files = collection(FILES_COLLECTION)
    files.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)], name="ix_storage_user_created")
    files.create_index([("public_id", ASCENDING)], unique=True, name="uq_storage_cloud_public_id")
    files.create_index([("asset_id", ASCENDING)], unique=True, sparse=True, name="uq_storage_cloud_asset_id")
    usage = collection(USAGE_COLLECTION)
    usage.create_index("user_id", unique=True, name="uq_storage_usage_user")
    _INDEXES_READY = True


def _owner():
    user_id = str(current_user_id() or "").strip()
    if not user_id:
        raise APIError("Authentication is required.", 401, "authentication_required")
    return user_id


def _entitlement(user_id, *, require_cloud_mode=True):
    snapshot = _storage_snapshot(user_id)
    if not snapshot.get("cloud_storage_entitled"):
        raise APIError("An active RevelaAI subscription with cloud-storage capacity is required.", 403, "cloud_storage_entitlement_required")
    if not snapshot.get("cloud_storage_available"):
        raise APIError("Private cloud storage is not operational. Local storage remains available.", 503, "storage_provider_not_configured")
    if require_cloud_mode and snapshot.get("mode") not in {"cloud", "hybrid"}:
        raise APIError("Select cloud or hybrid storage before uploading cloud files.", 409, "cloud_storage_not_selected")
    return snapshot


def _reserve_quota(user_id, size_bytes, quota_bytes):
    usage = collection(USAGE_COLLECTION)
    now = _now()
    try:
        usage.update_one(
            {"user_id": user_id},
            {"$setOnInsert": {"used_bytes": 0, "created_at": now}},
            upsert=True,
        )
    except DuplicateKeyError:
        # A concurrent first upload may win the unique user row insert.
        pass
    reserved = usage.find_one_and_update(
        {
            "user_id": user_id,
            "$expr": {
                "$lte": [
                    {"$add": [{"$ifNull": ["$used_bytes", 0]}, int(size_bytes)]},
                    int(quota_bytes),
                ]
            },
        },
        {"$inc": {"used_bytes": int(size_bytes)}, "$set": {"updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not reserved:
        raise APIError("This upload exceeds the remaining cloud-storage quota.", 413, "cloud_storage_quota_exceeded")
    return int(reserved.get("used_bytes") or 0)


def _release_quota(user_id, size_bytes):
    collection(USAGE_COLLECTION).update_one(
        {"user_id": user_id},
        {"$inc": {"used_bytes": -int(size_bytes)}, "$set": {"updated_at": _now()}},
    )


def _destroy_cloud_asset(public_id, resource_type, delivery_type="authenticated"):
    """Best-effort cleanup across delivery types if a provider response is malformed."""
    candidates = []
    for candidate in (delivery_type, "authenticated", "private", "upload"):
        if candidate in {"authenticated", "private", "upload"} and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        try:
            result = uploader.destroy(
                public_id,
                resource_type=resource_type,
                type=candidate,
                invalidate=True,
            )
            if str(result.get("result") or "").lower() == "ok":
                return True
        except Exception:
            continue
    return False


def _validate_file(path, filename):
    extension = Path(filename).suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        kind, resource_type = "image", "image"
        try:
            from PIL import Image, UnidentifiedImageError
            with Image.open(path) as image:
                detected = str(image.format or "").upper()
                allowed = {
                    "JPEG": {".jpg", ".jpeg"}, "PNG": {".png"},
                    "WEBP": {".webp"}, "GIF": {".gif"},
                }
                if extension not in allowed.get(detected, set()):
                    raise APIError("Image content does not match its extension.", 422, "invalid_image_format")
                image.verify()
        except APIError:
            raise
        except Exception as exc:
            raise APIError("The image file is invalid.", 422, "invalid_image_file") from exc
    elif extension in VIDEO_EXTENSIONS:
        kind, resource_type = "video", "video"
        with open(path, "rb") as stream:
            header = stream.read(16)
        if extension in {".mp4", ".mov", ".m4v"} and (len(header) < 8 or header[4:8] != b"ftyp"):
            raise APIError("The video file content is invalid.", 422, "invalid_video_file")
        if extension == ".webm" and not header.startswith(bytes.fromhex("1a45dfa3")):
            raise APIError("The video file content is invalid.", 422, "invalid_video_file")
    elif extension in DOCUMENT_EXTENSIONS:
        kind, resource_type = "document", "raw"
        with open(path, "rb") as stream:
            header = stream.read(8)
        if extension == ".pdf" and not header.startswith(b"%PDF-"):
            raise APIError("The selected file is not a valid PDF.", 422, "invalid_pdf_file")
        if extension in {".docx", ".xlsx", ".pptx"} and not header.startswith(b"PK"):
            raise APIError("The selected Office document is invalid.", 422, "invalid_office_document")
        if extension in {".txt", ".csv"}:
            try:
                with open(path, "rb") as stream:
                    stream.read(8192).decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise APIError("Text documents must use UTF-8 encoding.", 422, "invalid_text_document") from exc
    else:
        raise APIError("Supported files are images, videos, PDF, DOCX, XLSX, PPTX, TXT and CSV.", 422, "unsupported_storage_file")
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return kind, resource_type, extension.lstrip("."), mime_type


def _public_file(document):
    created_at = document.get("created_at")
    return {
        "id": str(document.get("_id")),
        "file_name": document.get("file_name"),
        "kind": document.get("kind"),
        "mime_type": document.get("mime_type"),
        "format": document.get("format"),
        "size_bytes": int(document.get("size_bytes") or 0),
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
    }


def _usage_snapshot(user_id, entitlement):
    row = collection(USAGE_COLLECTION).find_one({"user_id": user_id}) or {}
    used = max(0, int(row.get("used_bytes") or 0))
    quota = int(entitlement.get("cloud_quota_bytes") or 0)
    return {
        "used_bytes": used,
        "quota_bytes": quota,
        "available_bytes": max(0, quota - used),
        "used_gb": round(used / (1024 ** 3), 4),
        "quota_gb": entitlement.get("cloud_quota_gb", 0),
    }


@revenue_bp.get("/storage/files")
@require_authenticated
def storage_list_files():
    user_id = _owner()
    entitlement = _storage_snapshot(user_id)
    _ensure_indexes()
    rows = collection(FILES_COLLECTION).find({"user_id": user_id}).sort("created_at", DESCENDING).limit(200)
    files = [_public_file(row) for row in rows]
    return jsonify({"success": True, "files": files, "usage": _usage_snapshot(user_id, entitlement)}), 200


@revenue_bp.post("/storage/files")
@require_authenticated
def storage_upload_file():
    user_id = _owner()
    entitlement = _entitlement(user_id)
    upload = request.files.get("file")
    if not upload or not upload.filename:
        raise APIError("Choose a file to upload.", 400, "storage_file_required")
    filename = Path(upload.filename.replace("\\", "/")).name[:180]
    if not filename or filename in {".", ".."}:
        raise APIError("The file name is invalid.", 422, "invalid_storage_filename")
    if request.content_length and request.content_length > MAX_FILE_BYTES + 1024 * 1024:
        raise APIError("Files may not exceed 100 MB.", 413, "storage_file_too_large")

    _configure_cloudinary()
    _ensure_indexes()
    temp_path = None
    public_id = None
    resource_type = None
    delivery_type = "authenticated"
    reserved_bytes = 0
    try:
        with tempfile.NamedTemporaryFile(prefix="revelacode-private-", suffix=Path(filename).suffix.lower(), delete=False) as temporary:
            temp_path = temporary.name
            total_bytes = 0
            while True:
                chunk = upload.stream.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_FILE_BYTES:
                    raise APIError("Files may not exceed 100 MB.", 413, "storage_file_too_large")
                temporary.write(chunk)
        if total_bytes <= 0:
            raise APIError("The selected file is empty.", 422, "empty_storage_file")

        kind, resource_type, file_format, mime_type = _validate_file(temp_path, filename)
        _reserve_quota(user_id, total_bytes, entitlement["cloud_quota_bytes"])
        reserved_bytes = total_bytes

        user_folder = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:24]
        public_id = "revelacode/private-storage/" + user_folder + "/" + uuid4().hex
        result = uploader.upload(
            temp_path,
            resource_type=resource_type,
            type="authenticated",
            folder="revelacode/private-storage/" + user_folder,
            public_id=public_id.rsplit("/", 1)[-1],
            overwrite=False,
            unique_filename=False,
            use_filename=False,
        )
        cloud_public_id = str(result.get("public_id") or "")
        delivery_type = str(result.get("type") or "authenticated").lower()
        if cloud_public_id:
            public_id = cloud_public_id
        if not cloud_public_id or delivery_type != "authenticated":
            raise APIError("The private storage provider did not confirm authenticated asset delivery.", 502, "storage_provider_invalid_response")

        actual_size = int(result.get("bytes") or total_bytes)
        if actual_size != reserved_bytes:
            _release_quota(user_id, reserved_bytes)
            reserved_bytes = 0
            _reserve_quota(user_id, actual_size, entitlement["cloud_quota_bytes"])
            reserved_bytes = actual_size

        document = {
            "user_id": user_id,
            "file_name": filename,
            "kind": kind,
            "mime_type": mime_type,
            "format": str(result.get("format") or file_format).lower(),
            "size_bytes": actual_size,
            "provider": "cloudinary",
            "public_id": cloud_public_id,
            "resource_type": resource_type,
            "delivery_type": delivery_type,
            "created_at": _now(),
        }
        if result.get("asset_id"):
            document["asset_id"] = str(result["asset_id"])
        usage_snapshot = _usage_snapshot(user_id, entitlement)
        inserted = collection(FILES_COLLECTION).insert_one(document)
        document["_id"] = inserted.inserted_id
        return jsonify({
            "success": True,
            "file": _public_file(document),
            "usage": usage_snapshot,
            "message": "File stored privately in RevelaAI cloud storage.",
        }), 201
    except APIError:
        if public_id and resource_type:
            _destroy_cloud_asset(public_id, resource_type, delivery_type)
        if reserved_bytes:
            _release_quota(user_id, reserved_bytes)
        raise
    except Exception as exc:
        if public_id and resource_type:
            _destroy_cloud_asset(public_id, resource_type, delivery_type)
        if reserved_bytes:
            _release_quota(user_id, reserved_bytes)
        raise APIError("The private cloud upload failed. No cloud file was registered.", 502, "storage_upload_failed") from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


@revenue_bp.get("/storage/files/<file_id>/download")
@require_authenticated
def storage_download_file(file_id):
    user_id = _owner()
    _configure_cloudinary()
    try:
        object_id = ObjectId(file_id)
    except (InvalidId, TypeError, ValueError):
        raise APIError("A valid storage file ID is required.", 422, "invalid_storage_file_id")
    document = collection(FILES_COLLECTION).find_one({"_id": object_id, "user_id": user_id})
    if not document:
        raise APIError("The requested file was not found.", 404, "storage_file_not_found")
    expires_at = int(time.time()) + 300
    url = utils.private_download_url(
        document["public_id"],
        document.get("format") or "bin",
        resource_type=document.get("resource_type") or "raw",
        type="authenticated",
        expires_at=expires_at,
    )
    return jsonify({
        "success": True,
        "download_url": url,
        "expires_at": expires_at,
        "expires_in_seconds": 300,
        "file": _public_file(document),
    }), 200


@revenue_bp.delete("/storage/files/<file_id>")
@require_authenticated
def storage_delete_file(file_id):
    user_id = _owner()
    _configure_cloudinary()
    try:
        object_id = ObjectId(file_id)
    except (InvalidId, TypeError, ValueError):
        raise APIError("A valid storage file ID is required.", 422, "invalid_storage_file_id")
    files = collection(FILES_COLLECTION)
    document = files.find_one({"_id": object_id, "user_id": user_id})
    if not document:
        raise APIError("The requested file was not found.", 404, "storage_file_not_found")
    result = uploader.destroy(
        document["public_id"],
        resource_type=document.get("resource_type") or "raw",
        type="authenticated",
        invalidate=True,
    )
    if str(result.get("result") or "").lower() not in {"ok", "not found"}:
        raise APIError("The cloud provider did not confirm file deletion.", 502, "storage_delete_unconfirmed")
    deleted = files.delete_one({"_id": object_id, "user_id": user_id})
    if deleted.deleted_count:
        _release_quota(user_id, int(document.get("size_bytes") or 0))
    return jsonify({"success": True, "deleted": bool(deleted.deleted_count), "file_id": file_id}), 200
