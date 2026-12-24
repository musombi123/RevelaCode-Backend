# backend/jumuiya/community/routes.py

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from bson import ObjectId
from bson.errors import InvalidId

import cloudinary
from cloudinary import uploader
from PIL import Image, UnidentifiedImageError
from flask import Blueprint, request

from backend.db import get_db

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.audit import log_action
from backend.jumuiya.core.health import database_health
from backend.jumuiya.core.database import collection
from backend.jumuiya.core.permissions import (
    require_authenticated,
    current_user_id,
)
from backend.jumuiya.core.responses import (
    ok,
    created,
)

from backend.jumuiya.community import (
    discovery,
    group_services,
    messaging,
    schemas,
    services,
)
from backend.jumuiya.marketplace import services as marketplace_services


# =========================================================
# BLUEPRINT
# =========================================================

community_bp = Blueprint(
    "jumuiya_community",
    __name__,
)


# =========================================================
# REQUEST HELPERS
# =========================================================

def body():
    """
    Read and validate a JSON request body.

    Community mutation endpoints should never silently accept arbitrary
    request payloads.
    """
    data = request.get_json(
        silent=True,
    )

    if not isinstance(
        data,
        dict,
    ):
        raise APIError(
            "JSON request body is required.",
            400,
            "invalid_json",
        )

    return data


def parse_limit(
    default=30,
    maximum=100,
):
    """
    Parse a bounded result limit.

    Existing clients that provide malformed limits retain the old behavior:
    the default is used rather than throwing an unexpected server error.
    """
    raw = request.args.get(
        "limit",
        default,
    )

    try:
        value = int(raw)
    except (
        TypeError,
        ValueError,
    ):
        value = default

    return max(
        1,
        min(
            value,
            maximum,
        ),
    )


def parse_list_arg(
    name: str,
) -> list[str]:
    """
    Parse repeated or comma-separated query parameters.

    Supported:

        ?hub=biashara&hub=shamba

    and:

        ?hubs=biashara,shamba
    """
    values = request.args.getlist(name)

    if not values:
        singular = request.args.get(name)

        if singular:
            values = [singular]

    result: list[str] = []

    for value in values:
        if not isinstance(value, str):
            continue

        for item in value.split(","):
            item = item.strip()

            if item and item not in result:
                result.append(item)

    return result


def candidate_limit_for_discovery(
    limit: int,
) -> int:
    """
    Fetch a larger candidate pool before ranking.

    Ranking works better when Discovery can choose among more candidates than
    the exact number eventually returned to the user.
    """
    return min(
        100,
        max(
            50,
            limit * 4,
        ),
    )


# =========================================================
# COMMUNITY INTELLIGENCE HELPERS
# =========================================================

def discovery_cross_hub_candidates(
    user_id,
    *,
    query=None,
    hubs=None,
    category=None,
    limit=100,
):
    """
    Build a bounded, public-safe candidate pool from connected Jumuiya
    surfaces. Each source retains its own eligibility rules; this function
    only maps allowlisted fields into the shared Discovery contract.

    Included sources:
      - active Community posts (via services.feed)
      - active Marketplace listings (via marketplace.services.listings,
        including its verified-farmer / reviewed-farm safeguards)
      - eligible public member directory profiles (users projection only)

    Private group membership, private business records, contact details,
    account credentials and school/farm operational records are not searched.
    """
    normalized_hubs = {
        str(value or "").strip().lower()
        for value in (hubs or [])
        if str(value or "").strip()
    }
    normalized_query = str(query or "").strip().lower()
    candidates = feed_candidates(
        user_id,
        category=category,
        hub=next(iter(normalized_hubs), None) if len(normalized_hubs) == 1 else None,
        search=query or None,
        limit=min(100, max(50, limit * 4)),
    )

    # Marketplace listings are exposed through the existing eligibility
    # service. Never query the collection directly here: that would bypass
    # its Shamba farmer and farm verification checks.
    marketplace_hubs = ("biashara", "shamba", "elimu", "community")
    requested_market_hubs = [
        hub for hub in marketplace_hubs
        if not normalized_hubs or hub in normalized_hubs
    ]
    seen_listing_ids = set()
    for market_hub in requested_market_hubs:
        try:
            listings = marketplace_services.listings(
                user_id=user_id,
                hub=market_hub,
                category=category,
            )
        except Exception:
            # Discovery remains available when an optional connected surface
            # is temporarily unavailable; do not fabricate replacement data.
            continue

        for listing in listings[:100]:
            if not isinstance(listing, dict):
                continue
            title = str(listing.get("title") or "").strip()
            description = str(listing.get("description") or "").strip()
            listing_hub = str(listing.get("hub") or market_hub).strip().lower()
            listing_id = str(listing.get("id") or listing.get("_id") or "")
            if not title or not listing_id or listing_id in seen_listing_ids:
                continue
            if normalized_hubs and listing_hub not in normalized_hubs:
                continue
            searchable = " ".join((
                title,
                description,
                str(listing.get("category") or ""),
                str(listing.get("location") or ""),
            )).lower()
            if normalized_query and normalized_query not in searchable:
                continue
            seen_listing_ids.add(listing_id)
            candidates.append({
                "id": "listing:" + listing_id,
                "entity_id": listing_id,
                "entity_type": "product",
                "type": "offer",
                "post_type": "offer",
                "hub": listing_hub,
                "title": title[:180],
                "name": title[:180],
                "description": description[:600],
                "body": description[:600],
                "category": str(listing.get("category") or "")[:80],
                "location": str(listing.get("location") or "")[:120],
                "price": listing.get("price"),
                "currency": str(listing.get("currency") or "KES")[:3],
                "unit": str(listing.get("unit") or "")[:40],
                "quantity_available": listing.get("quantity_available"),
                "created_at": listing.get("created_at"),
                "source": {
                    "hub": listing_hub,
                    "type": "listing",
                    "id": listing_id,
                },
            })

    # The member directory is intentionally a narrow public projection.
    # Keep its eligibility rule aligned with /community/members.
    try:
        if normalized_hubs and "community" not in normalized_hubs:
            rows = []
        else:
            blocked_status = (
                "inactive", "disabled", "suspended", "blocked", "banned",
                "deleted", "revoked", "pending_invitation",
            )
            member_query = {
                "$and": [
                    {"is_active": {"$ne": False}},
                    {"status": {"$not": {
                        "$regex": r"^(" + "|".join(blocked_status) + r")$",
                        "$options": "i",
                    }}},
                ]
            }
            if normalized_query:
                import re as _re
                escaped = _re.escape(str(query).strip())
                member_query["$and"].append({
                    "$or": [
                        {field: {"$regex": escaped, "$options": "i"}}
                        for field in ("full_name", "fullName", "display_name", "name", "username")
                    ]
                })
            rows = list(
                get_db()["users"].find(
                    member_query,
                    {
                        "_id": 1, "id": 1, "user_id": 1,
                        "full_name": 1, "fullName": 1, "display_name": 1,
                        "name": 1, "username": 1,
                        "avatar_url": 1, "avatar": 1, "profile_image": 1,
                        "created_at": 1, "joined_at": 1,
                    },
                ).sort([("created_at", -1), ("_id", -1)]).limit(100)
            )
        member_ids = [
            str(row.get("id") or row.get("user_id") or row.get("_id"))
            for row in rows
            if row.get("id") is not None or row.get("user_id") is not None or row.get("_id") is not None
        ]
        profile_by_user = {}
        if member_ids:
            profiles = collection("jumuiya_profiles").find(
                {"user_id": {"$in": member_ids}},
                {"_id": 0, "user_id": 1, "full_name": 1, "avatar_url": 1},
            )
            profile_by_user = {
                str(profile.get("user_id")): profile
                for profile in profiles
                if profile.get("user_id") is not None
            }
        for row in rows:
            raw_id = row.get("id") or row.get("user_id") or row.get("_id")
            if raw_id is None:
                continue
            member_id = str(raw_id)
            profile = profile_by_user.get(member_id, {})
            name = (
                profile.get("full_name") or row.get("full_name")
                or row.get("fullName") or row.get("display_name")
                or row.get("name") or row.get("username") or "RevelaCode member"
            )
            avatar = (
                profile.get("avatar_url") or row.get("avatar_url")
                or row.get("avatar") or row.get("profile_image")
            )
            joined = row.get("created_at") or row.get("joined_at")
            if isinstance(joined, datetime):
                joined = joined.isoformat()
            candidates.append({
                "id": "member:" + member_id,
                "entity_id": member_id,
                "entity_type": "person",
                "type": "person",
                "hub": "community",
                "title": str(name)[:120],
                "name": str(name)[:120],
                "avatar_url": str(avatar)[:1000] if avatar else None,
                "created_at": joined,
                "source": {"hub": "community", "type": "member", "id": member_id},
            })
    except Exception:
        # The separately authenticated member-directory route remains
        # available; a profile lookup failure must not break post discovery.
        pass

    return candidates



def feed_candidates(
    user_id,
    *,
    category=None,
    hub=None,
    post_type=None,
    search=None,
    limit=100,
):
    """
    Fetch Community candidates from the existing service layer.

    services.py remains responsible for:
        - MongoDB access
        - publication state
        - existing ownership/source checks
        - author attachment
        - reactions
        - serialization

    discovery.py then decides what deserves attention.
    """
    return services.feed(
        user_id=user_id,
        category=category,
        hub=hub,
        post_type=post_type,
        search=search,
        limit=limit,
    )


def ranked_surface(
    user_id,
    *,
    surface="pulse",
    category=None,
    hub=None,
    post_type=None,
    search=None,
    limit=30,
    mode="relevant",
    intent=None,
):
    """
    Build a smart Community surface from the existing feed candidates.

    For now the candidate source is Community's existing feed/service layer.
    This gives us a safe compatibility bridge.

    Later Discovery can receive candidates from:
        Community
        Biashara
        Shamba
        Elimu
        Marketplace
    directly.
    """
    candidate_pool = candidate_limit_for_discovery(
        limit,
    )

    candidates = feed_candidates(
        user_id,
        category=category,
        hub=hub,
        post_type=post_type,
        search=search,
        limit=candidate_pool,
    )

    user_context = {
        # These fields are intentionally optional.
        #
        # The discovery engine will safely operate with an incomplete
        # context. As richer profile/preferences services are introduced,
        # this context can be populated centrally.
        "active_hubs": [],
        "hubs": [],
        "preferred_hubs": [],
        "interests": [],
        "topics": [],
        "categories": [],
        "blocked_users": [],
        "muted_users": [],
        "hidden_items": [],
        "reported_items": [],
        "viewed_items": [],
        "interacted_items": [],
        "opened_items": [],
        "connected_user_ids": [],
    }

    # -----------------------------------------------------
    # PULSE
    # -----------------------------------------------------

    if surface == "pulse":
        results = discovery.build_pulse(
            candidates,
            user_context=user_context,
            limit=limit,
            mode=mode,
        )

        return results

    # -----------------------------------------------------
    # THREADS
    # -----------------------------------------------------

    if surface == "threads":
        thread_types = {
            "discussion",
            "question",
            "knowledge",
            "help",
            "request",
            "service_needed",
        }
        thread_candidates = [
            candidate
            for candidate in candidates
            if str(
                candidate.get("post_type")
                or candidate.get("type")
                or candidate.get("category")
                or "discussion"
            ).strip().lower() in thread_types
        ]
        return discovery.rank_candidates(
            thread_candidates,
            user_context=user_context,
            mode="recent",
            limit=limit,
            diversify=False,
        )

    # -----------------------------------------------------
    # DISCOVERY
    # -----------------------------------------------------

    if surface == "discovery":
        results = discovery.build_discovery(
            candidates,
            user_context=user_context,
            query=search,
            intent=intent,
            limit=limit,
        )

        return results

    # -----------------------------------------------------
    # NEARBY
    # -----------------------------------------------------

    if surface == "nearby":
        return discovery.nearby(
            candidates,
            user_context=user_context,
            limit=limit,
        )

    # -----------------------------------------------------
    # OPPORTUNITIES
    # -----------------------------------------------------

    if surface == "opportunities":
        return discovery.opportunities(
            candidates,
            user_context=user_context,
            limit=limit,
        )

    # -----------------------------------------------------
    # TRUSTED
    # -----------------------------------------------------

    if surface == "trusted":
        return discovery.trusted(
            candidates,
            user_context=user_context,
            limit=limit,
        )

    # -----------------------------------------------------
    # EXPLORATION
    # -----------------------------------------------------

    if surface == "exploration":
        return discovery.exploration(
            candidates,
            user_context=user_context,
            limit=limit,
        )

    raise APIError(
        "Unsupported Community surface.",
        400,
        "invalid_community_surface",
    )


# =========================================================
# HEALTH
# =========================================================

@community_bp.get("/health")
def health():
    dependency = database_health()
    return ok({
        "hub": "community",
        "status": dependency["status"],
        "mongo_connected": dependency["mongo_connected"],
        "dependencies": {"shared_mongodb": dependency},
        "version": "2.0",
        "features": [
            "pulse", "discovery", "groups", "threads", "matter_messaging",
            "actions", "trust", "posts", "comments", "reactions",
            "ecosystem_context", "notifications",
        ],
    })


# =========================================================
# PUBLIC COMMUNITY SHARE PAGES
# Anonymous, read-only endpoints for the Community subdomain.
# The services enforce published + visibility=public on every result.
# =========================================================

@community_bp.get("/public/feed")
def get_public_feed():
    query = request.args.get("q", request.args.get("search", "")).strip()
    if len(query) > 100:
        raise APIError("Search query must be 100 characters or fewer.", 422, "search_query_too_long")
    return ok({
        "posts": services.public_feed(
            limit=parse_limit(default=30, maximum=50),
            search=query or None,
        )
    })


@community_bp.get("/public/posts/<post_id>")
def get_public_post(post_id):
    return ok({"post": services.public_post(post_id)})


@community_bp.get("/public/profiles/<profile_id>")
def get_public_profile(profile_id):
    return ok(
        services.public_profile(
            profile_id,
            limit=parse_limit(default=20, maximum=50),
        )
    )


@community_bp.get("/public/media/<media_id>")
def get_public_media(media_id):
    return ok(services.public_media(media_id))


# =========================================================
# SMART PULSE
# =========================================================

@community_bp.get("/pulse")
@require_authenticated
def get_pulse():
    """
    Smart Community Pulse.

    Answers:

        "What is useful to me right now?"

    Supported modes:

        relevant
        recent
        nearby
        actionable
        trusted
        discovery
    """
    user_id = current_user_id()

    limit = parse_limit(
        default=30,
        maximum=50,
    )

    mode = (
        request.args.get(
            "mode",
            "relevant",
        )
        .strip()
        .lower()
    )

    return ok(
        ranked_surface(
            user_id,
            surface="pulse",
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
            mode=mode,
        )
    )


# =========================================================
# COMMUNITY MEDIA UPLOAD
# =========================================================

COMMUNITY_MEDIA_COLLECTION = "jumuiya_community_media"
COMMUNITY_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
COMMUNITY_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}
COMMUNITY_DOCUMENT_EXTENSIONS = {".pdf"}
COMMUNITY_IMAGE_MAX_BYTES = 12 * 1024 * 1024
COMMUNITY_VIDEO_MAX_BYTES = 50 * 1024 * 1024
COMMUNITY_DOCUMENT_MAX_BYTES = 25 * 1024 * 1024


def _configure_community_cloudinary():
    cloudinary_url = os.getenv("CLOUDINARY_URL", "").strip()
    if cloudinary_url:
        cloudinary.config(secure=True)
        return

    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME", "").strip()
    api_key = os.getenv("CLOUDINARY_API_KEY", "").strip()
    api_secret = os.getenv("CLOUDINARY_API_SECRET", "").strip()
    if not all((cloud_name, api_key, api_secret)):
        raise APIError(
            "Community media storage is not configured. Configure Cloudinary on the backend.",
            503,
            "media_storage_not_configured",
        )

    cloudinary.config(
        cloud_name=cloud_name,
        api_key=api_key,
        api_secret=api_secret,
        secure=True,
    )


def _community_media_response(document):
    return {
        "id": str(document["_id"]),
        "url": document.get("secure_url", ""),
        "file_name": document.get("file_name", "media"),
        "kind": document.get("kind", "image"),
        "mime_type": document.get("mime_type", ""),
        "format": document.get("format", ""),
        "size_bytes": int(document.get("size_bytes", 0) or 0),
        "created_at": document.get("created_at").isoformat()
        if isinstance(document.get("created_at"), datetime)
        else None,
    }


@community_bp.post("/media/upload")
@require_authenticated
def upload_community_media():
    """Upload an image/video for an authenticated Community post."""
    user_id = str(current_user_id())
    upload = request.files.get("file")

    if not upload or not upload.filename:
        raise APIError("Choose an image or video to upload.", 400, "media_file_required")

    file_name = Path(upload.filename.replace("\\", "/")).name[:180]
    extension = Path(file_name).suffix.lower()
    if extension in COMMUNITY_IMAGE_EXTENSIONS:
        kind = "image"
        resource_type = "image"
        max_bytes = COMMUNITY_IMAGE_MAX_BYTES
    elif extension in COMMUNITY_VIDEO_EXTENSIONS:
        kind = "video"
        resource_type = "video"
        max_bytes = COMMUNITY_VIDEO_MAX_BYTES
    elif extension in COMMUNITY_DOCUMENT_EXTENSIONS:
        kind = "document"
        resource_type = "raw"
        max_bytes = COMMUNITY_DOCUMENT_MAX_BYTES
    else:
        raise APIError(
            "Supported files are JPG, PNG, WEBP, GIF, MP4, MOV, M4V, WEBM and PDF.",
            422,
            "unsupported_media_type",
        )

    if request.content_length and request.content_length > max_bytes + 1024 * 1024:
        raise APIError("The uploaded file is too large.", 413, "media_file_too_large")

    _configure_community_cloudinary()
    temp_path = None
    cloud_public_id = None
    cloud_resource_type = resource_type

    try:
        with tempfile.NamedTemporaryFile(
            prefix="community-media-",
            suffix=extension,
            delete=False,
        ) as temporary:
            temp_path = temporary.name
            total_bytes = 0
            while True:
                chunk = upload.stream.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise APIError(
                        "The uploaded file exceeds the allowed size.",
                        413,
                        "media_file_too_large",
                    )
                temporary.write(chunk)

        if not total_bytes:
            raise APIError("The uploaded file is empty.", 422, "empty_media_file")

        if kind == "image":
            try:
                with Image.open(temp_path) as image:
                    detected = str(image.format or "").upper()
                    permitted = {
                        "JPEG": {".jpg", ".jpeg"},
                        "PNG": {".png"},
                        "WEBP": {".webp"},
                        "GIF": {".gif"},
                    }
                    if extension not in permitted.get(detected, set()):
                        raise APIError(
                            "Image content does not match its file extension.",
                            422,
                            "invalid_image_format",
                        )
                    image.verify()
            except APIError:
                raise
            except (UnidentifiedImageError, OSError, ValueError):
                raise APIError("The uploaded image is invalid.", 422, "invalid_image_file")
        elif kind == "document":
            try:
                with open(temp_path, "rb") as pdf_file:
                    signature = pdf_file.read(5)
                if signature != b"%PDF-":
                    raise APIError(
                        "The selected file is not a valid PDF document.",
                        422,
                        "invalid_pdf_file",
                    )
            except APIError:
                raise
            except OSError as exc:
                raise APIError(
                    "The PDF document could not be validated.",
                    422,
                    "invalid_pdf_file",
                ) from exc

        cloud_result = uploader.upload(
            temp_path,
            resource_type=resource_type,
            folder="revelacode/community",
            public_id=uuid4().hex,
            overwrite=False,
            unique_filename=False,
            use_filename=False,
        )
        secure_url = str(cloud_result.get("secure_url") or "")
        cloud_public_id = cloud_result.get("public_id")
        if not secure_url.startswith("https://") or not cloud_public_id:
            raise APIError(
                "The media provider returned an invalid upload result.",
                502,
                "media_storage_invalid_response",
            )

        document = {
            "uploaded_by_user_id": user_id,
            "file_name": file_name,
            "kind": kind,
            "mime_type": str(upload.mimetype or ""),
            "format": str(cloud_result.get("format") or extension.lstrip(".")),
            "size_bytes": int(cloud_result.get("bytes") or total_bytes),
            "secure_url": secure_url,
            "public_id": cloud_public_id,
            "resource_type": resource_type,
            "created_at": datetime.now(timezone.utc),
        }

        inserted = collection(COMMUNITY_MEDIA_COLLECTION).insert_one(document)
        document["_id"] = inserted.inserted_id

        try:
            log_action(
                user_id,
                "community.media.uploaded",
                "community_media",
                inserted.inserted_id,
                {"kind": kind, "size_bytes": document["size_bytes"]},
            )
        except Exception:
            # Audit failure must not invalidate a successful, already-persisted upload.
            pass

        from backend.jumuiya.core.responses import created
        return created(
            {"attachment": _community_media_response(document)},
            "Community media uploaded.",
        )

    except APIError:
        raise
    except Exception as exc:
        if cloud_public_id:
            try:
                uploader.destroy(
                    cloud_public_id,
                    resource_type=cloud_resource_type,
                    invalidate=True,
                )
            except Exception:
                pass
        raise APIError(
            "Community media upload failed. Check Cloudinary configuration and try again.",
            502,
            "media_upload_failed",
        ) from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


# =========================================================
# COMMUNITY GROUPS
# =========================================================

@community_bp.get("/groups")
@require_authenticated
def get_groups():
    result = group_services.list_groups(
        current_user_id(),
        category=request.args.get("category"),
        search=request.args.get(
            "q",
            request.args.get("search", ""),
        ),
        mine=request.args.get(
            "mine",
            "",
        ).strip().lower() in {
            "1",
            "true",
            "yes",
        },
        limit=parse_limit(
            default=100,
            maximum=100,
        ),
    )

    return ok(result)


@community_bp.post("/groups")
@require_authenticated
def create_group():
    result = group_services.create_group(
        current_user_id(),
        body(),
    )

    return created(
        {"group": result},
        "Community group created.",
    )


@community_bp.get("/groups/<group_id>")
@require_authenticated
def get_group(group_id):
    result = group_services.get_group(
        current_user_id(),
        group_id,
    )

    return ok({
        "group": result,
    })


@community_bp.get("/groups/<group_id>/files")
@require_authenticated
def get_group_files(group_id):
    result = group_services.list_group_files(
        current_user_id(),
        group_id,
        limit=parse_limit(default=50, maximum=100),
    )
    return ok(result)


@community_bp.post("/groups/<group_id>/files")
@require_authenticated
def share_group_file(group_id):
    result = group_services.share_group_file(
        current_user_id(),
        group_id,
        body(),
    )
    return created(
        {"file": result},
        "PDF shared with the Community group.",
    )


@community_bp.post("/groups/<group_id>/join")
@require_authenticated
def join_group(group_id):
    result = group_services.join_group(
        current_user_id(),
        group_id,
    )

    return ok(
        {"group": result},
        "You have joined the community group.",
    )


@community_bp.delete("/groups/<group_id>/join")
@require_authenticated
def leave_group(group_id):
    result = group_services.leave_group(
        current_user_id(),
        group_id,
    )

    return ok(
        {"group": result},
        "You have left the community group.",
    )


# =========================================================
# DISCOVERY
# =========================================================

@community_bp.get("/discovery")
@require_authenticated
def get_discovery():
    """
    Discovery answers:

        "Who / what / where can I connect with?"

    Examples:

        /discovery?q=mathematics
        /discovery?q=tomatoes&intent=buy
        /discovery?intent=work
        /discovery?hub=shamba
    """
    user_id = current_user_id()

    query = (
        request.args.get(
            "q",
            "",
        )
        .strip()
    )

    intent = (
        request.args.get(
            "intent",
            "",
        )
        .strip()
        .lower()
        or None
    )

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    hubs = parse_list_arg(
        "hub",
    )

    entity_types = parse_list_arg(
        "type",
    )

    candidates = discovery_cross_hub_candidates(
        user_id,
        query=query or None,
        hubs=hubs,
        category=request.args.get("category"),
        limit=candidate_limit_for_discovery(limit),
    )

    user_context = {
        "active_hubs": [],
        "hubs": hubs,
        "preferred_hubs": hubs,
        "interests": [],
        "topics": [],
        "categories": [],
        "blocked_users": [],
        "muted_users": [],
        "hidden_items": [],
        "reported_items": [],
        "viewed_items": [],
        "interacted_items": [],
        "opened_items": [],
        "connected_user_ids": [],
        "discovery_intent": intent,
    }

    return ok(
        discovery.build_discovery(
            candidates,
            user_context=user_context,
            query=query or None,
            intent=intent,
            entity_types=entity_types or None,
            hubs=hubs or None,
            limit=limit,
        )
    )


# =========================================================
# NEARBY
# =========================================================

@community_bp.get("/nearby")
@require_authenticated
def get_nearby():
    user_id = current_user_id()

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    return ok(
        ranked_surface(
            user_id,
            surface="nearby",
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
        )
    )


# =========================================================
# OPPORTUNITIES
# =========================================================

@community_bp.get("/opportunities")
@require_authenticated
def get_opportunities():
    user_id = current_user_id()

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    return ok(
        ranked_surface(
            user_id,
            surface="opportunities",
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
        )
    )


# =========================================================
# TRUSTED
# =========================================================

@community_bp.get("/trusted")
@require_authenticated
def get_trusted():
    user_id = current_user_id()

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    return ok(
        ranked_surface(
            user_id,
            surface="trusted",
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
        )
    )


# =========================================================
# EXPLORATION
# =========================================================

@community_bp.get("/exploration")
@require_authenticated
def get_exploration():
    user_id = current_user_id()

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    return ok(
        ranked_surface(
            user_id,
            surface="exploration",
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
        )
    )


# =========================================================
# LEGACY / COMPATIBLE FEED
# =========================================================

@community_bp.get("/feed")
@require_authenticated
def get_feed():
    """
    Existing frontend-compatible feed endpoint.

    By default it now behaves as the intelligent Pulse.

    Examples:

        /feed
        /feed?mode=recent
        /feed?mode=nearby
        /feed?mode=actionable
        /feed?mode=trusted

    Existing filters remain supported.
    """
    user_id = current_user_id()

    limit = parse_limit(
        default=30,
        maximum=100,
    )

    surface = (
        request.args.get(
            "surface",
            "pulse",
        )
        .strip()
        .lower()
    )

    mode = (
        request.args.get(
            "mode",
            "relevant",
        )
        .strip()
        .lower()
    )

    # Preserve the original feed behavior whenever an explicitly unsupported
    # surface is not requested.
    if surface == "pulse":
        return ok(
            ranked_surface(
                user_id,
                surface="pulse",
                category=request.args.get(
                    "category",
                ),
                hub=request.args.get(
                    "hub",
                ),
                post_type=request.args.get(
                    "type",
                ),
                search=request.args.get(
                    "search",
                ),
                limit=limit,
                mode=mode,
            )
        )

    return ok(
        ranked_surface(
            user_id,
            surface=surface,
            category=request.args.get(
                "category",
            ),
            hub=request.args.get(
                "hub",
            ),
            post_type=request.args.get(
                "type",
            ),
            search=request.args.get(
                "search",
            ),
            limit=limit,
            mode=mode,
        )
    )


# =========================================================
# CREATE POST
# =========================================================

@community_bp.post("/posts")
@require_authenticated
def create_post():
    payload = schemas.create_post_payload(
        body()
    )

    return created(
        services.create_post(
            current_user_id(),
            payload,
        ),
        "Community post published.",
    )


# =========================================================
# UPDATE POST
# =========================================================

@community_bp.put(
    "/posts/<post_id>"
)
@require_authenticated
def edit_post(post_id):
    payload = schemas.update_post_payload(
        body()
    )

    return ok(
        services.update_post(
            current_user_id(),
            post_id,
            payload,
        ),
        "Post updated.",
    )


# =========================================================
# DELETE POST
# =========================================================

@community_bp.delete(
    "/posts/<post_id>"
)
@require_authenticated
def remove_post(post_id):
    return ok(
        services.delete_post(
            current_user_id(),
            post_id,
        ),
        "Post deleted.",
    )


# =========================================================
# COMMENTS
# =========================================================

@community_bp.get(
    "/posts/<post_id>/comments"
)
@require_authenticated
def get_comments(post_id):
    return ok(
        services.comments(
            post_id,
            limit=parse_limit(
                default=100,
                maximum=200,
            ),
        )
    )


@community_bp.post(
    "/posts/<post_id>/comments"
)
@require_authenticated
def add_comment(post_id):
    data = body()

    comment_body = data.get(
        "body",
        "",
    )

    if not isinstance(
        comment_body,
        str,
    ):
        raise APIError(
            "body must be text.",
            422,
            "validation_error",
        )

    comment_body = comment_body.strip()

    if not comment_body:
        raise APIError(
            "Comment cannot be empty.",
            422,
            "validation_error",
        )

    if len(comment_body) > 3000:
        raise APIError(
            "Comment must not exceed 3000 characters.",
            422,
            "validation_error",
        )

    return created(
        services.add_comment(
            current_user_id(),
            post_id,
            comment_body,
        ),
        "Comment added.",
    )


# =========================================================
# REACTION
# =========================================================

@community_bp.post(
    "/posts/<post_id>/react"
)
@require_authenticated
def react(post_id):
    return ok(
        services.react(
            current_user_id(),
            post_id,
        )
    )


# =========================================================
# SEARCH
# =========================================================

@community_bp.get("/search")
@require_authenticated
def search():
    query = (
        request.args.get(
            "q",
            "",
        )
        .strip()
    )

    if not query:
        raise APIError(
            "Search query is required.",
            422,
            "search_query_required",
        )

    limit = parse_limit(
        default=20,
        maximum=50,
    )

    results = services.search(
        current_user_id(),
        query,
        limit=limit,
    )

    # Search remains a direct search operation, but ranking now makes the
    # returned results useful rather than purely chronological.
    user_context = {
        "active_hubs": [],
        "hubs": [],
        "preferred_hubs": [],
        "interests": [],
        "topics": [],
        "categories": [],
        "blocked_users": [],
        "muted_users": [],
        "hidden_items": [],
        "reported_items": [],
        "viewed_items": [],
        "interacted_items": [],
        "opened_items": [],
        "connected_user_ids": [],
    }

    ranked = discovery.rank_candidates(
        results,
        user_context=user_context,
        mode="discovery",
        limit=limit,
        diversify=True,
    )

    return ok(
        ranked
    )

# =========================================================
# MEMBER CONTACT PREFERENCES
# =========================================================

COMMUNITY_CONTACT_PREFERENCES = "jumuiya_community_contact_preferences"


def _normalize_whatsapp_number(value):
    if value is None:
        value = ""

    if not isinstance(value, str):
        raise APIError(
            "phone_number must be text.",
            422,
            "validation_error",
        )

    value = value.strip()

    if len(value) > 24 or (value and not re.fullmatch(r"\+?[0-9\s().-]+", value)):
        raise APIError(
            "Enter a valid WhatsApp number using digits and an optional leading +.",
            422,
            "invalid_phone_number",
        )

    digits = re.sub(r"[^0-9]", "", value)

    # Accept common Kenyan local mobile formats as well as international
    # numbers so the generated wa.me link always receives a country code.
    if digits.startswith("00"):
        digits = digits[2:]
    elif len(digits) == 10 and digits.startswith("0"):
        digits = "254" + digits[1:]
    elif len(digits) == 9 and digits[0] in {"1", "7"}:
        digits = "254" + digits

    if digits and not 8 <= len(digits) <= 15:
        raise APIError(
            "Use an international WhatsApp number or a valid Kenyan mobile number.",
            422,
            "invalid_phone_number",
        )

    return f"+{digits}" if digits else ""


@community_bp.get("/contact-preferences")
@require_authenticated
def get_contact_preferences():
    user_id = str(current_user_id())

    document = collection(
        COMMUNITY_CONTACT_PREFERENCES
    ).find_one(
        {"user_id": user_id},
        {"_id": 0, "enabled": 1, "phone_number": 1},
    ) or {}

    phone_number = document.get("phone_number", "")
    if not isinstance(phone_number, str):
        phone_number = ""

    return ok({
        "enabled": bool(document.get("enabled", False)),
        "phone_number": phone_number,
    })


@community_bp.put("/contact-preferences")
@require_authenticated
def save_contact_preferences():
    data = body()
    enabled = data.get("enabled", False)

    if not isinstance(enabled, bool):
        raise APIError(
            "enabled must be true or false.",
            422,
            "validation_error",
        )

    phone_number = _normalize_whatsapp_number(
        data.get("phone_number", "")
    )

    if enabled and not phone_number:
        raise APIError(
            "Add a valid WhatsApp number before enabling private contact.",
            422,
            "invalid_phone_number",
        )

    user_id = str(current_user_id())
    now = datetime.now(timezone.utc)

    collection(
        COMMUNITY_CONTACT_PREFERENCES
    ).update_one(
        {"user_id": user_id},
        {
            "$set": {
                "enabled": enabled,
                "phone_number": phone_number,
                "updated_at": now,
            },
            "$setOnInsert": {
                "user_id": user_id,
                "created_at": now,
            },
        },
        upsert=True,
    )

    try:
        log_action(
            user_id,
            "community.contact_preferences.updated",
            "community_contact_preferences",
            user_id,
            {"enabled": enabled},
        )
    except Exception:
        # Auditing must not turn a successfully stored preference into a
        # failed request; never put the actual phone number in the audit log.
        pass

    return ok(
        {
            "enabled": enabled,
            "phone_number": phone_number,
        },
        "Community contact preferences saved.",
    )


@community_bp.get("/members")
@require_authenticated
def list_registered_members():
    """
    Return the authenticated, verified and active RevelaCode member directory.

    Membership is sourced from the authoritative users collection, not the
    Community feed. Only allowlisted public profile fields are returned.
    Contact details, credentials, roles and private account metadata are never
    included in this response.
    """
    try:
        page = int(request.args.get("page", "1"))
    except (TypeError, ValueError):
        raise APIError(
            "page must be a whole number.",
            422,
            "invalid_pagination",
        )

    if page < 1:
        raise APIError(
            "page must be at least 1.",
            422,
            "invalid_pagination",
        )

    limit = parse_limit(default=50, maximum=100)
    search = str(request.args.get("search") or "").strip()
    if len(search) > 100:
        raise APIError(
            "search must not exceed 100 characters.",
            422,
            "invalid_search",
        )

    # Keep this eligibility rule aligned with the Jumuiya auth bridge:
    # unverified, suspended, blocked and soft-deleted accounts are not members
    # who can enter the authenticated Community workspace.
    blocked_status = (
        "inactive",
        "disabled",
        "suspended",
        "blocked",
        "banned",
        "deleted",
        "revoked",
        "pending_invitation",
    )
    clauses = [
        {"is_active": {"$ne": False}},
        {
            "status": {
                "$not": {
                    "$regex": r"^(" + "|".join(blocked_status) + r")$",
                    "$options": "i",
                }
            }
        },
    ]

    if search:
        escaped = re.escape(search)
        clauses.append({
            "$or": [
                {field: {"$regex": escaped, "$options": "i"}}
                for field in ("full_name", "fullName", "display_name", "name", "username")
            ]
        })

    query = {"$and": clauses}
    users = get_db()["users"]
    total = users.count_documents(query)
    rows = list(
        users.find(
            query,
            {
                "_id": 1,
                "id": 1,
                "user_id": 1,
                "full_name": 1,
                "fullName": 1,
                "display_name": 1,
                "name": 1,
                "username": 1,
                "avatar_url": 1,
                "avatar": 1,
                "profile_image": 1,
                "created_at": 1,
                "joined_at": 1,
            },
        )
        .sort([("created_at", -1), ("_id", -1)])
        .skip((page - 1) * limit)
        .limit(limit)
    )

    user_ids = []
    for row in rows:
        member_id = row.get("id") or row.get("user_id") or row.get("_id")
        if member_id is not None:
            user_ids.append(str(member_id))

    profile_by_user = {}
    if user_ids:
        profile_rows = collection("jumuiya_profiles").find(
            {"user_id": {"$in": user_ids}},
            {
                "_id": 0,
                "user_id": 1,
                "full_name": 1,
                "avatar_url": 1,
            },
        )
        profile_by_user = {
            str(profile.get("user_id")): profile
            for profile in profile_rows
            if profile.get("user_id") is not None
        }

    def public_text(value, maximum=240):
        if not isinstance(value, (str, int, float)):
            return ""
        return " ".join(str(value).split())[:maximum]

    items = []
    for row in rows:
        raw_id = row.get("id") or row.get("user_id") or row.get("_id")
        if raw_id is None:
            continue

        member_id = str(raw_id)
        profile = profile_by_user.get(member_id, {})
        name = (
            profile.get("full_name")
            or row.get("full_name")
            or row.get("fullName")
            or row.get("display_name")
            or row.get("name")
            or row.get("username")
            or "RevelaCode member"
        )
        avatar = (
            profile.get("avatar_url")
            or row.get("avatar_url")
            or row.get("avatar")
            or row.get("profile_image")
        )
        joined = row.get("created_at") or row.get("joined_at")
        if isinstance(joined, datetime):
            joined = joined.isoformat()
        elif joined is not None:
            joined = public_text(joined, 64)

        items.append({
            "id": member_id,
            "name": public_text(name, 120) or "RevelaCode member",
            "avatar_url": public_text(avatar, 1000) or None,
            "joined_at": joined or None,
        })

    total_pages = (total + limit - 1) // limit if total else 0
    return ok(
        {
            "items": items,
            "count": len(items),
        },
        meta={
            "page": page,
            "limit": limit,
            "total": total,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_previous": page > 1,
        },
    )


@community_bp.get("/members/<member_id>/whatsapp-contact")
@require_authenticated
def get_member_whatsapp_contact(member_id):
    """
    Return a WhatsApp deep link only when the member explicitly opted in.

    A supplied post_id must belong to the requested member. The phone number
    itself is never returned by this endpoint.
    """
    requester_id = str(current_user_id())
    normalized_member_id = str(member_id or "").strip()

    if not normalized_member_id:
        raise APIError(
            "Member ID is required.",
            400,
            "invalid_member_id",
        )

    if requester_id == normalized_member_id:
        return ok({
            "available": False,
            "contact_url": None,
        })

    post_id = request.args.get("post_id", "").strip()
    if post_id:
        try:
            post_object_id = ObjectId(post_id)
        except (InvalidId, TypeError, ValueError):
            raise APIError(
                "Invalid Community post ID.",
                400,
                "invalid_post_id",
            )

        post = collection("jumuiya_community_posts").find_one({
            "_id": post_object_id,
            "author_user_id": normalized_member_id,
            "status": {"$nin": ["deleted", "hidden"]},
        })

        if not post:
            raise APIError(
                "The Community post was not found for this member.",
                404,
                "community_post_not_found",
            )

    preferences = collection(
        COMMUNITY_CONTACT_PREFERENCES
    ).find_one(
        {
            "user_id": normalized_member_id,
            "enabled": True,
        },
        {"_id": 0, "phone_number": 1},
    )

    if not preferences:
        return ok({
            "available": False,
            "contact_url": None,
        })

    phone_number = preferences.get("phone_number", "")
    digits = re.sub(r"[^0-9]", "", phone_number) if isinstance(phone_number, str) else ""

    if not 8 <= len(digits) <= 15:
        return ok({
            "available": False,
            "contact_url": None,
        })

    return ok({
        "available": True,
        "contact_url": f"https://wa.me/{digits}",
    })


# ============================================================
# PARTICIPANT-SCOPED COMMUNITY MATTERS AND MESSAGES
# ============================================================

@community_bp.get("/matters")
@require_authenticated
def get_matters():
    """List only conversations in which the authenticated user participates."""
    return ok(
        messaging.list_matters(
            current_user_id(),
            limit=parse_limit(default=30, maximum=100),
        )
    )


@community_bp.post("/matters")
@require_authenticated
def create_matter():
    """Create a direct/post-related conversation or return its existing thread."""
    return created(
        {"matter": messaging.create_matter(current_user_id(), body())},
        "Community conversation ready.",
    )


@community_bp.get("/matters/<matter_id>/messages")
@require_authenticated
def get_matter_messages(matter_id):
    """List a bounded page of messages after participant authorization."""
    return ok(
        messaging.list_messages(
            current_user_id(),
            matter_id,
            limit=parse_limit(default=100, maximum=200),
        )
    )


@community_bp.post("/matters/<matter_id>/messages")
@require_authenticated
def send_matter_message(matter_id):
    """Persist a message from the authenticated conversation participant."""
    return created(
        {"message": messaging.send_message(current_user_id(), matter_id, body())},
        "Message sent.",
    )


@community_bp.patch("/matters/<matter_id>/status")
@require_authenticated
def update_matter_status(matter_id):
    """Allow either participant to update the matter lifecycle."""
    return ok(
        {"matter": messaging.update_status(current_user_id(), matter_id, body())},
        "Matter status updated.",
    )
