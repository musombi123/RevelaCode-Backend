# backend/user_profile/auth_gate.py

from __future__ import annotations

import hmac
import json
import os
import random
import secrets
import re
import threading

import jwt
from bson import ObjectId
from bson.errors import InvalidId

from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from flask import Blueprint, jsonify, request
from backend.email_service import send_verification_email
from backend.support_config import is_configured_super_admin
from werkzeug.security import (
    check_password_hash,
    generate_password_hash,
)


# =========================================================
# ENVIRONMENT
# =========================================================

load_dotenv()

ADMIN_API_KEY = os.getenv(
    "ADMIN_API_KEY",
    "",
)

SUPPORT_API_KEY = os.getenv(
    "SUPPORT_API_KEY",
    "",
)

JWT_SECRET = os.getenv(
    "JWT_SECRET"
)

JWT_ALGORITHM = "HS256"

# Match the role allowlist used by existing platform-administration routes.
PLATFORM_ADMIN_ROLES = frozenset({
    "admin",
    "platform_admin",
    "super_admin",
    "revelacode_admin",
})

JWT_EXPIRES_HOURS = int(
    os.getenv(
        "JWT_EXPIRES_HOURS",
        "24",
    )
)


# =========================================================
# VALIDATE JWT CONFIGURATION
# =========================================================

if not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET is not configured."
    )


# =========================================================
# MONGO SETUP
# =========================================================

try:

    from backend.db import db

    MONGO_AVAILABLE = True

    users_col = db.get_collection(
        "users"
    )

except Exception as exc:
    # Production account creation must never silently fall back to a local
    # JSON file: that creates accounts which do not exist in MongoDB and
    # cannot be found by other instances or services.
    if (
        os.getenv("RENDER", "").strip().casefold() == "true"
        or os.getenv("FLASK_ENV", "").strip().casefold() == "production"
        or os.getenv("ENVIRONMENT", "").strip().casefold() == "production"
    ):
        raise RuntimeError(
            "MongoDB is required in production; refusing to start authentication "
            "with file-based user storage."
        ) from exc

    MONGO_AVAILABLE = False
    users_col = None


# =========================================================
# DATA FOLDER / FILE SETUP
# =========================================================

BASE_DIR = os.path.dirname(
    os.path.dirname(
        os.path.abspath(__file__)
    )
)

DATA_DIR = os.path.join(
    BASE_DIR,
    "data",
)

os.makedirs(
    DATA_DIR,
    exist_ok=True,
)

USERS_FILE = os.path.join(
    DATA_DIR,
    "users.json",
)

file_lock = threading.Lock()


# =========================================================
# FILE HELPERS
# =========================================================

def atomic_write(
    filepath,
    data,
):
    import shutil
    import tempfile

    os.makedirs(
        os.path.dirname(filepath),
        exist_ok=True,
    )

    with tempfile.NamedTemporaryFile(
        "w",
        dir=os.path.dirname(filepath),
        delete=False,
        encoding="utf-8",
    ) as temp_file:

        json.dump(
            data,
            temp_file,
            indent=2,
        )

        temp_name = temp_file.name

    shutil.move(
        temp_name,
        filepath,
    )


def load_users_file():
    if not os.path.exists(
        USERS_FILE
    ):
        return {}

    try:

        with open(
            USERS_FILE,
            "r",
            encoding="utf-8",
        ) as file:

            return json.load(file)

    except (
        json.JSONDecodeError,
        OSError,
    ):

        return {}


def save_users_file(
    users: dict,
):
    with file_lock:

        atomic_write(
            USERS_FILE,
            users,
        )


def get_user_from_file(
    contact,
):
    users = load_users_file()

    return users.get(
        contact
    )


# =========================================================
# BLUEPRINT
# =========================================================

auth_bp = Blueprint(
    "auth_bp",
    __name__,
)

# Shared with RevelaAI's existing internal AI Gateway. Keep this
# credential server-side in both services; never expose it to clients.
REVELAAI_SERVICE_KEY = os.getenv(
    "REVELAAI_SERVICE_KEY",
    "",
).strip()


@auth_bp.route(
    "/api/auth/verify/<user_id>",
    methods=["GET"],
)
def verify_user_for_revelaai(user_id: str):
    """Verify that a RevelaCode user exists without exposing user data.

    This service-to-service endpoint intentionally returns only the
    requested ID and existence status. It never returns contact details,
    profile fields, or authentication data.
    """
    configured_key = REVELAAI_SERVICE_KEY
    presented_key = request.headers.get(
        "X-REVELAAI-SERVICE-KEY",
        "",
    ).strip()

    if not configured_key:
        return jsonify(
            success=False,
            code="service_verification_not_configured",
        ), 503

    if not presented_key or not hmac.compare_digest(
        presented_key,
        configured_key,
    ):
        return jsonify(
            success=False,
            code="service_verification_forbidden",
        ), 403

    normalized_id = str(user_id or "").strip()
    if not normalized_id or len(normalized_id) > 128:
        return jsonify(
            exists=False,
            userId=normalized_id,
        ), 404

    user = None
    if MONGO_AVAILABLE and users_col is not None:
        try:
            if ObjectId.is_valid(normalized_id):
                user = users_col.find_one(
                    {"_id": ObjectId(normalized_id)},
                    {"_id": 1, "id": 1, "user_id": 1},
                )
            else:
                user = users_col.find_one(
                    {"$or": [
                        {"id": normalized_id},
                        {"user_id": normalized_id},
                    ]},
                    {"_id": 1, "id": 1, "user_id": 1},
                )
        except Exception:
            # Do not fall back to a potentially stale local mirror when
            # Mongo is configured but temporarily unavailable.
            return jsonify(
                success=False,
                code="user_verification_unavailable",
            ), 503
    else:
        try:
            for record in load_users_file().values():
                if not isinstance(record, dict):
                    continue
                record_id = str(
                    record.get("_id")
                    or record.get("id")
                    or record.get("user_id")
                    or ""
                )
                if record_id == normalized_id:
                    user = record
                    break
        except Exception:
            return jsonify(
                success=False,
                code="user_verification_unavailable",
            ), 503

    if not user:
        return jsonify(
            exists=False,
            userId=normalized_id,
        ), 404

    actual_id = str(
        user.get("_id")
        or user.get("id")
        or user.get("user_id")
        or normalized_id
    )
    return jsonify(
        exists=(actual_id == normalized_id),
        userId=actual_id,
    ), 200


def _auth_profile_verified(value) -> bool:
    """Interpret database verification flags without truthy-string mistakes."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value or "").strip().casefold() in {"true", "1", "yes", "verified"}


@auth_bp.route(
    "/api/auth/me",
    methods=["GET"],
)
def authenticated_user_me():
    """Return the current user's canonical ID from the existing RevelaCode JWT."""
    authorization = request.headers.get("Authorization", "").strip()
    if not authorization.startswith("Bearer "):
        return jsonify(success=False, code="authentication_required"), 401

    token = authorization[7:].strip()
    if not token:
        return jsonify(success=False, code="authentication_required"), 401

    try:
        claims = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        return jsonify(success=False, code="token_expired"), 401
    except jwt.InvalidTokenError:
        return jsonify(success=False, code="invalid_token"), 401

    user_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
    if not user_id or len(user_id) > 128:
        return jsonify(success=False, code="invalid_user_identity"), 401

    profile_projection = {
        "_id": 1,
        "id": 1,
        "user_id": 1,
        "full_name": 1,
        "fullName": 1,
        "name": 1,
        "username": 1,
        "contact": 1,
        "email": 1,
        "phone": 1,
        "role": 1,
        "roles": 1,
        "verified": 1,
        "is_verified": 1,
        "status": 1,
        "is_active": 1,
        "token_version": 1,
        "created_at": 1,
        "joined_at": 1,
        "hub_usage": 1,
        "current_hubs": 1,
        "hubs": 1,
        "enabled_hubs": 1,
    }
    user = None
    try:
        if MONGO_AVAILABLE and users_col is not None:
            if ObjectId.is_valid(user_id):
                user = users_col.find_one(
                    {"_id": ObjectId(user_id)},
                    profile_projection,
                )
            if user is None:
                user = users_col.find_one(
                    {"$or": [{"id": user_id}, {"user_id": user_id}]},
                    profile_projection,
                )
        else:
            for record in load_users_file().values():
                if not isinstance(record, dict):
                    continue
                candidate = str(
                    record.get("_id") or record.get("id") or record.get("user_id") or ""
                )
                if candidate == user_id:
                    user = record
                    break
    except Exception:
        return jsonify(success=False, code="user_lookup_unavailable"), 503

    if not user:
        return jsonify(success=False, code="user_not_found"), 404

    if int(claims.get("token_version") or 0) != int(user.get("token_version") or 0):
        return jsonify(success=False, authenticated=False, code="session_revoked", message="This session has been revoked. Sign in again."), 401

    account_ids = {
        str(value).strip()
        for value in (user.get("_id"), user.get("id"), user.get("user_id"))
        if value is not None and str(value).strip()
    }
    if user_id not in account_ids:
        return jsonify(success=False, code="user_identity_mismatch"), 403
    actual_id = str(user.get("_id") or user.get("id") or user.get("user_id") or user_id)

    # Ensure legacy/OAuth accounts also receive a username when their
    # backend-verified profile is first loaded.
    try:
        user = ensure_user_username(user)
    except Exception:
        return jsonify(success=False, code="username_assignment_failed", message="We could not prepare your account username. Please try again."), 503

    account_status = str(user.get("status") or "active").strip().casefold()
    if user.get("is_active") is False or account_status in {"inactive", "disabled", "suspended", "blocked", "banned", "deleted", "revoked", "locked"}:
        return jsonify(success=False, authenticated=False, code="account_inactive", message="This account is not active."), 403

    raw_roles = user.get("roles")
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    if not isinstance(raw_roles, list):
        raw_roles = []
    canonical_roles = list(dict.fromkeys(
        [str(role).strip() for role in raw_roles if str(role).strip()]
        + ([str(user.get("role")).strip()] if user.get("role") else [])
    )) or ["user"]
    configured_owner = is_configured_super_admin(actual_id, user)
    if configured_owner and "super_admin" not in {value.casefold() for value in canonical_roles}:
        canonical_roles.append("super_admin")
    canonical_role = "super_admin" if configured_owner else (str(user.get("role") or canonical_roles[0]).strip() or "user")
    verified_value = user.get("verified")
    if verified_value is None:
        verified_value = user.get("is_verified", False)
    verified = _auth_profile_verified(verified_value)
    safe_user = {
        "id": actual_id,
        "user_id": actual_id,
        "full_name": user.get("full_name") or user.get("fullName") or user.get("name") or user.get("username") or "",
        "name": user.get("name") or user.get("full_name") or user.get("fullName") or user.get("username") or "",
        "username": user.get("username") or "",
        "contact": user.get("contact") or user.get("email") or user.get("phone") or "",
        "email": user.get("email") or "",
        "phone": user.get("phone") or "",
        "role": canonical_role,
        "roles": canonical_roles,
        "verified": verified,
        "account_status": user.get("status") or ("active" if verified else "unverified"),
        "created_at": user.get("created_at") or user.get("joined_at"),
        "hub_usage": user.get("hub_usage") or user.get("current_hubs") or user.get("hubs") or user.get("enabled_hubs") or [],
    }

    return jsonify(
        success=True,
        authenticated=True,
        userId=actual_id,
        id=actual_id,
        user=safe_user,
        role=canonical_role,
        roles=canonical_roles,
    ), 200



@auth_bp.route(
    "/api/auth/verify-admin",
    methods=["GET"],
)
def verify_admin_for_revelaai():
    """Verify the signed-in user's CURRENT database role for privileged AI routes.

    This endpoint does not trust browser role flags or role claims from a JWT.
    The JWT establishes identity; the current user record establishes role.
    """
    authorization = (request.headers.get("Authorization") or "").strip()
    if not authorization.startswith("Bearer "):
        return jsonify(success=False, authorized=False, code="authentication_required"), 401

    token = authorization[7:].strip()
    if not token:
        return jsonify(success=False, authorized=False, code="authentication_required"), 401

    try:
        claims = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        return jsonify(success=False, authorized=False, code="token_expired"), 401
    except jwt.InvalidTokenError:
        return jsonify(success=False, authorized=False, code="invalid_token"), 401

    user_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
    if not user_id or len(user_id) > 128:
        return jsonify(success=False, authorized=False, code="invalid_user_identity"), 401

    user = None
    try:
        if MONGO_AVAILABLE and users_col is not None:
            projection = {
                "_id": 1,
                "id": 1,
                "user_id": 1,
                "role": 1,
                "roles": 1,
                "status": 1,
                "is_active": 1,
                "email": 1,
                "contact": 1,
            }
            if ObjectId.is_valid(user_id):
                user = users_col.find_one({"_id": ObjectId(user_id)}, projection)
            if user is None:
                user = users_col.find_one(
                    {"$or": [{"id": user_id}, {"user_id": user_id}]},
                    projection,
                )
        else:
            for record in load_users_file().values():
                if not isinstance(record, dict):
                    continue
                candidate = str(
                    record.get("_id") or record.get("id") or record.get("user_id") or ""
                )
                if candidate == user_id:
                    user = record
                    break
    except Exception:
        return jsonify(success=False, authorized=False, code="role_lookup_unavailable"), 503

    if not user:
        return jsonify(success=False, authorized=False, code="user_not_found"), 404

    canonical_id = str(user.get("_id") or user.get("id") or user.get("user_id") or "")
    if not canonical_id or canonical_id != user_id:
        return jsonify(success=False, authorized=False, code="user_identity_mismatch"), 403

    # Resolve account state and roles from the current database document.
    # Browser/JWT role claims are never used. Revocation takes effect immediately.
    account_status = str(user.get("status") or "active").strip().casefold()
    if user.get("is_active") is False or account_status in {
        "inactive", "disabled", "suspended", "blocked", "banned",
        "deleted", "revoked", "pending_invitation", "locked",
    }:
        return jsonify(
            success=False,
            authenticated=True,
            authorized=False,
            code="account_inactive",
            userId=canonical_id,
            role=str(user.get("role") or "user").strip().casefold(),
        ), 403

    raw_roles = user.get("roles")
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    elif not isinstance(raw_roles, (list, tuple, set)):
        raw_roles = []

    current_roles = {
        str(value).strip().casefold()
        for value in raw_roles
        if str(value or "").strip()
    }
    singular_role = str(user.get("role") or "").strip().casefold()
    if singular_role:
        current_roles.add(singular_role)
    configured_owner = is_configured_super_admin(canonical_id, user)
    if configured_owner:
        current_roles.add("super_admin")
        singular_role = "super_admin"

    authorized_roles = sorted(current_roles.intersection(PLATFORM_ADMIN_ROLES))
    if not authorized_roles:
        return jsonify(
            success=False,
            authenticated=True,
            authorized=False,
            code="admin_required",
            userId=canonical_id,
            role=singular_role or "user",
            roles=sorted(current_roles),
        ), 403

    # Prefer the canonical singular role when it is itself privileged; otherwise
    # return one of the current database roles that grants platform-admin access.
    role = singular_role if singular_role in PLATFORM_ADMIN_ROLES else authorized_roles[0]
    return jsonify(
        success=True,
        authenticated=True,
        authorized=True,
        userId=canonical_id,
        role=role,
        roles=sorted(current_roles),
    ), 200


# =========================================================
# TIME / VERIFICATION
# =========================================================

def now():
    """
    Return timezone-aware UTC datetime.
    """

    return datetime.now(
        timezone.utc
    )


def expires_in(
    minutes=10,
):
    return (
        now()
        + timedelta(
            minutes=minutes
        )
    )


def is_expired(
    value,
):
    """
    Safely check whether an ISO datetime has expired.
    """

    try:

        parsed = datetime.fromisoformat(
            value
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        return now() > parsed

    except (
        TypeError,
        ValueError,
    ):

        return True


def generate_code():
    return str(
        random.randint(
            100000,
            999999,
        )
    )

USERNAME_PATTERN = re.compile(r"^[a-z][a-z0-9._]{2,19}$")


def normalize_username(value):
    return str(value or "").strip().casefold()


def username_is_available(username, exclude_user_id=None):
    normalized = normalize_username(username)
    if not normalized:
        return False
    if MONGO_AVAILABLE and users_col is not None:
        query = {"username": {"$regex": "^" + re.escape(normalized) + "$", "$options": "i"}}
        if exclude_user_id and ObjectId.is_valid(str(exclude_user_id)):
            query["_id"] = {"$ne": ObjectId(str(exclude_user_id))}
        return users_col.find_one(query, {"_id": 1}) is None
    for record in load_users_file().values():
        if not isinstance(record, dict):
            continue
        if normalize_username(record.get("username")) == normalized:
            record_id = str(record.get("_id") or record.get("id") or record.get("user_id") or "")
            if not exclude_user_id or record_id != str(exclude_user_id):
                return False
    return True


def generate_system_username():
    # Random suffix avoids leaking names or contact details into public handles.
    for _ in range(20):
        candidate = "member" + secrets.token_hex(3)
        if username_is_available(candidate):
            return candidate
    raise RuntimeError("Could not allocate a unique username.")


def ensure_user_username(user):
    """Assign and persist a unique system username for legacy accounts."""
    if not isinstance(user, dict):
        raise RuntimeError("Cannot assign a username to an invalid account.")
    existing = normalize_username(user.get("username"))
    if existing:
        return user
    for _ in range(20):
        candidate = generate_system_username()
        if MONGO_AVAILABLE and users_col is not None:
            identity_query = {"_id": user["_id"]} if user.get("_id") is not None else {"contact": user.get("contact")}
            identity_query["$or"] = [
                {"username": {"$exists": False}},
                {"username": None},
                {"username": ""},
            ]
            users_col.update_one(identity_query, {"$set": {"username": candidate}})
            refreshed = users_col.find_one(
                {"_id": user["_id"]} if user.get("_id") is not None else {"contact": user.get("contact")}
            )
            if refreshed:
                user = refreshed
                if normalize_username(user.get("username")):
                    return user
        else:
            user["username"] = candidate
            save_user_to_file(user)
            return user
    raise RuntimeError("Could not persist a unique username for this account.")


# =========================================================
# MONGO SERIALIZATION
# =========================================================

def sanitize_mongo_doc(
    doc: dict,
) -> dict:

    if not doc:
        return doc

    doc_copy = doc.copy()

    if "_id" in doc_copy:

        doc_copy["_id"] = str(
            doc_copy["_id"]
        )

    return doc_copy


# =========================================================
# FILE USER STORAGE
# =========================================================

def save_user_to_file(
    user_data,
):
    users = load_users_file()

    users[
        user_data["contact"]
    ] = sanitize_mongo_doc(
        user_data
    )

    save_users_file(
        users
    )


# =========================================================
# JWT
# =========================================================

def create_access_token(
    user,
    mfa_verified: bool = False,
):
    """
    Create the access token used by the existing
    RevelaCode frontend and Jumuiya.

    The JWT contains identity information only.
    Authentication remains backed by the existing
    RevelaCode users collection.
    """

    user_id = (
        user.get("_id")
        or user.get("id")
        or user.get("user_id")
    )

    if user_id is None:
        raise RuntimeError(
            "Cannot create JWT: user has no ID."
        )

    issued_at = now()

    expires_at = (
        issued_at
        + timedelta(
            hours=JWT_EXPIRES_HOURS
        )
    )

    roles = user.get(
        "roles"
    )

    if isinstance(
        roles,
        str,
    ):
        roles = [roles]

    if not isinstance(
        roles,
        list,
    ):
        roles = [
            user.get(
                "role",
                "user",
            )
        ]

    roles = [
        str(role)
        for role in roles
        if role
    ]

    if not roles:
        roles = ["user"]

    payload = {
        "sub": str(user_id),
        "user_id": str(user_id),

        "contact": user.get(
            "contact",
            "",
        ),

        "full_name": user.get(
            "full_name",
            "",
        ),

        "role": user.get(
            "role",
            "user",
        ),

        "roles": roles,

        # Incremented by support ban/suspend/removal to invalidate all issued JWTs.
        "token_version": int(user.get("token_version") or 0),

        "verified": bool(
            user.get(
                "verified",
                False,
            )
        ),

        # A true claim is granted only after successful TOTP/recovery verification.
        "mfa_verified": bool(mfa_verified),

        "iat": issued_at,

        "exp": expires_at,
    }

    return jwt.encode(
        payload,
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


# =========================================================
# REGISTRATION
# =========================================================

@auth_bp.route(
    "/api/register",
    methods=["POST"],
)
def register():

    data = (
        request.get_json(
            silent=True
        )
        or {}
    )

    full_name = data.get(
        "full_name"
    )

    contact = str(data.get("contact") or "").strip()

    password = data.get(
        "password"
    )

    confirm = data.get(
        "confirm_password"
    )
    username = normalize_username(data.get("username"))

    if not all([
        full_name,
        contact,
        username,
        password,
        confirm,
    ]):

        return jsonify(
            success=False,
            message="All fields required",
        ), 400

    if password != confirm:

        return jsonify(
            success=False,
            message="Passwords do not match",
        ), 400

    if not USERNAME_PATTERN.fullmatch(username):
        return jsonify(
            success=False,
            code="invalid_username",
            message="Username must be 3–20 characters, start with a letter, and contain only letters, numbers, dots or underscores.",
        ), 422

    if not username_is_available(username):
        return jsonify(
            success=False,
            code="username_taken",
            message="That username is already taken. Choose another one.",
        ), 409

    # -----------------------------------------------------
    # EXISTING ACCOUNT CHECK
    # -----------------------------------------------------

    if (
        MONGO_AVAILABLE
        and users_col.find_one(
            {
                "contact": contact
            }
        )
    ):

        return jsonify(
            success=False,
            message="Account already exists",
        ), 400

    if get_user_from_file(
        contact
    ):

        return jsonify(
            success=False,
            message="Account already exists",
        ), 400

    # -----------------------------------------------------
    # USER DOCUMENT
    # -----------------------------------------------------

    user_data = {
        "full_name": full_name.strip(),

        "username": username,

        "contact": contact.strip(),

        "password": generate_password_hash(
            password
        ),

        "role": "user",

        "roles": [
            "user"
        ],

        "verified": False,

        "created_at": now().isoformat(),

        "verification": {},

        "history": [],

        "settings": {
            "theme": "light",
            "linked_accounts": [],
        },

        "domains": [],
    }

    # -----------------------------------------------------
    # MONGO
    # -----------------------------------------------------

    if MONGO_AVAILABLE:

        result = users_col.insert_one(
            user_data
        )

        user_data["_id"] = (
            result.inserted_id
        )

    # -----------------------------------------------------
    # FILE FALLBACK / MIRROR
    # -----------------------------------------------------

    save_user_to_file(
        user_data
    )

    return jsonify(
        success=True,
        message="Account created",
    ), 201


# =========================================================
# SUPPORT: RESEND ACCOUNT VERIFICATION
# =========================================================

@auth_bp.route(
    "/api/support/resend-verification",
    methods=["POST"],
)
def support_resend_verification():
    """Send a fresh activation code when support assists an unverified user."""
    authorization = (request.headers.get("Authorization") or "").strip()
    if not authorization.startswith("Bearer "):
        return jsonify(success=False, code="authentication_required"), 401

    try:
        claims = jwt.decode(
            authorization[7:].strip(),
            JWT_SECRET,
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.InvalidTokenError:
        return jsonify(success=False, code="invalid_token"), 401

    actor_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
    if not actor_id or len(actor_id) > 128:
        return jsonify(success=False, code="invalid_user_identity"), 401

    # Check the current stored role. Do not trust role claims supplied by the client/JWT.
    try:
        actor = None
        if MONGO_AVAILABLE and users_col is not None:
            projection = {"_id": 1, "id": 1, "user_id": 1, "role": 1, "roles": 1}
            if ObjectId.is_valid(actor_id):
                actor = users_col.find_one({"_id": ObjectId(actor_id)}, projection)
            if actor is None:
                actor = users_col.find_one(
                    {"$or": [{"id": actor_id}, {"user_id": actor_id}]},
                    projection,
                )
        else:
            for record in load_users_file().values():
                if not isinstance(record, dict):
                    continue
                if str(record.get("_id") or record.get("id") or record.get("user_id") or "") == actor_id:
                    actor = record
                    break
    except Exception:
        return jsonify(success=False, code="support_authorization_unavailable"), 503

    if not actor or str(actor.get("_id") or actor.get("id") or actor.get("user_id") or "") != actor_id:
        return jsonify(success=False, code="support_authorization_unavailable"), 403

    roles = actor.get("roles") if isinstance(actor.get("roles"), list) else []
    roles = {str(role).strip().casefold() for role in roles if role}
    role = str(actor.get("role") or "").strip().casefold()
    allowed_roles = {"support", "admin", "platform_admin", "super_admin", "revelacode_admin"}
    if role not in allowed_roles and not roles.intersection(allowed_roles):
        return jsonify(success=False, code="support_required"), 403

    data = request.get_json(silent=True) or {}
    contact = str(data.get("contact") or "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact):
        return jsonify(success=False, message="Enter the user's registered email address."), 422

    try:
        user = (
            users_col.find_one({"contact": contact})
            if MONGO_AVAILABLE and users_col is not None
            else get_user_from_file(contact)
        )
    except Exception:
        return jsonify(success=False, code="user_lookup_unavailable"), 503

    if not user:
        return jsonify(success=False, message="No account was found for that email address."), 404
    if _auth_profile_verified(user.get("verified", user.get("is_verified", False))):
        return jsonify(success=False, message="This account is already verified."), 409

    code = generate_code()
    verification_data = {"code": code, "expires": expires_in(10).isoformat()}
    try:
        if MONGO_AVAILABLE and users_col is not None:
            users_col.update_one({"contact": contact}, {"$set": {"verification": verification_data}})
            user = users_col.find_one({"contact": contact})
        else:
            user["verification"] = verification_data
        if user:
            save_user_to_file(user)

        send_verification_email(recipient=contact, code=code, purpose="support_activation")
    except Exception:
        if MONGO_AVAILABLE and users_col is not None:
            users_col.update_one({"contact": contact}, {"$unset": {"verification": ""}})
            user = users_col.find_one({"contact": contact})
        else:
            user.pop("verification", None)
        if user:
            save_user_to_file(user)
        return jsonify(
            success=False,
            message="Verification email could not be sent. Please check delivery configuration and try again.",
        ), 502

    return jsonify(
        success=True,
        message="A fresh 10-minute verification code was sent to the user's registered email address.",
    ), 200


# =========================================================
# REQUEST VERIFICATION CODE
# =========================================================

@auth_bp.route(
    "/api/request-code",
    methods=["POST"],
)
def request_code():

    data = (
        request.get_json(
            silent=True
        )
        or {}
    )

    contact = data.get(
        "contact"
    )

    contact = str(contact or "").strip()

    if not contact:
        return jsonify(
            success=False,
            message="Email address required",
        ), 400

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact):
        return jsonify(
            success=False,
            message="Enter a valid email address to receive your activation code.",
        ), 422

    user = (
        users_col.find_one({"contact": contact})
        if MONGO_AVAILABLE and users_col is not None
        else get_user_from_file(contact)
    )

    if not user:

        return jsonify(
            success=False,
            message="Account not found",
        ), 404

    code = generate_code()

    verification_data = {
        "code": code,
        "expires": expires_in(
            10
        ).isoformat(),
    }

    if MONGO_AVAILABLE:

        users_col.update_one(
            {
                "contact": contact
            },
            {
                "$set": {
                    "verification": verification_data
                }
            },
        )

        user = users_col.find_one(
            {
                "contact": contact
            }
        )

    else:

        user["verification"] = (
            verification_data
        )

    save_user_to_file(
        user
    )

    try:
        send_verification_email(
            recipient=contact,
            code=code,
            purpose="activation",
        )
    except Exception:
        # Do not leave a usable code behind when delivery failed.
        if MONGO_AVAILABLE:
            users_col.update_one(
                {"contact": contact},
                {"$unset": {"verification": ""}},
            )
            user = users_col.find_one({"contact": contact})
        else:
            user.pop("verification", None)
        if user:
            save_user_to_file(user)
        return jsonify(
            success=False,
            message="We could not send the activation email. Please try again shortly.",
        ), 502

    return jsonify(
        success=True,
        message="Activation code sent to your email address. It expires in 10 minutes.",
    ), 200


# =========================================================
# VERIFY ACCOUNT
# =========================================================

@auth_bp.route(
    "/api/verify",
    methods=["POST"],
)
def verify():

    data = (
        request.get_json(
            silent=True
        )
        or {}
    )

    contact = str(data.get("contact") or "").strip()
    code = str(data.get("code") or "").strip()

    if not contact or not code:
        return jsonify(
            success=False,
            message="Contact and code required",
        ), 400

    # The request contract for /api/request-code is the registered contact.
    # Resolve that same identifier here; do not reference a separate,
    # undefined username/login variable during email-code verification.
    if MONGO_AVAILABLE and users_col is not None:
        user = users_col.find_one({
            "contact": contact,
        })
    else:
        user = get_user_from_file(contact)

    if not user:
        return jsonify(
            success=False,
            message="Account not found",
        ), 404

    verification = user.get("verification")
    if not isinstance(verification, dict):
        verification = {}

    if str(verification.get("code") or "").strip() != code:
        return jsonify(
            success=False,
            message="Invalid code",
        ), 400

    if is_expired(verification.get("expires")):
        return jsonify(
            success=False,
            message="Code expired",
        ), 400

    # Consume the exact code that was checked. Matching the document ID and
    # code prevents a concurrently re-issued code from being consumed by an
    # older verification request.
    if MONGO_AVAILABLE and users_col is not None:
        user_filter = (
            {"_id": user["_id"]}
            if user.get("_id") is not None
            else {"contact": contact}
        )
        user_filter["verification.code"] = code

        update_result = users_col.update_one(
            user_filter,
            {
                "$set": {
                    "verified": True,
                },
                "$unset": {
                    "verification": "",
                },
            },
        )

        if update_result.modified_count != 1:
            current_user = users_col.find_one(
                {"contact": contact},
                {"verified": 1},
            )
            if not current_user or not current_user.get("verified"):
                return jsonify(
                    success=False,
                    code="verification_code_changed",
                    message="The verification code changed or was already used. Request a fresh code and try again.",
                ), 409

        user = users_col.find_one(
            {"contact": contact}
        )
    else:
        user["verified"] = True
        user.pop("verification", None)

    save_user_to_file(user)

    return jsonify(
        success=True,
        message="Account verified",
    ), 200


# =========================================================
# LOGIN
# =========================================================

@auth_bp.route(
    "/api/auth/login",
    methods=["POST"],
)
@auth_bp.route(
    "/api/login",
    methods=["POST"],
)
def login():

    data = (
        request.get_json(
            silent=True
        )
        or {}
    )

    identifier = str(
        data.get("identifier") or data.get("contact") or data.get("username") or ""
    ).strip()

    password = data.get(
        "password"
    )

    if not all([
        identifier,
        password,
    ]):

        return jsonify(
            success=False,
            message="Username, email/phone and password are required.",
        ), 400

    # -----------------------------------------------------
    # LOAD USER
    # -----------------------------------------------------

    if MONGO_AVAILABLE and users_col is not None:
        user = users_col.find_one({
            "$or": [
                {"contact": identifier},
                {"username": {"$regex": "^" + re.escape(identifier) + "$", "$options": "i"}},
            ]
        })
    else:
        user = get_user_from_file(identifier)
        if user is None:
            user = next(
                (
                    record for record in load_users_file().values()
                    if isinstance(record, dict)
                    and normalize_username(record.get("username")) == normalize_username(identifier)
                ),
                None,
            )

    if not user:

        return jsonify(
            success=False,
            message="Account not found",
        ), 404

    # -----------------------------------------------------
    # CURRENT ACCOUNT STATUS
    # -----------------------------------------------------

    account_status = str(user.get("status") or "active").strip().casefold()
    if user.get("is_active") is False or account_status in {
        "inactive", "disabled", "suspended", "blocked", "banned",
        "deleted", "revoked", "pending_invitation", "locked",
    }:
        return jsonify(
            success=False,
            code="account_inactive",
            message="This account is inactive or restricted. Contact RevelaCode Support.",
        ), 403

    # -----------------------------------------------------
    # VERIFICATION
    # -----------------------------------------------------

    if not user.get(
        "verified"
    ):

        return jsonify(
            success=False,
            code="account_not_verified",
            message="Account not verified. Request a new email verification code to activate your account.",
        ), 403

    # -----------------------------------------------------
    # PASSWORD
    # -----------------------------------------------------

    stored_password = user.get(
        "password"
    )

    if not stored_password:

        return jsonify(
            success=False,
            message="Account credentials are invalid",
        ), 401

    if not check_password_hash(
        stored_password,
        password,
    ):

        return jsonify(
            success=False,
            message="Invalid password",
        ), 401

    # Legacy accounts receive a stable system-generated username only
    # after their existing password has been verified successfully.
    try:
        user = ensure_user_username(user)
    except Exception:
        return jsonify(
            success=False,
            code="username_assignment_failed",
            message="We could not prepare your account username. Please try again.",
        ), 503

    # Keep the legacy contact key and the canonical username in sync.
    contact = str(user.get("contact") or "")

    # -----------------------------------------------------
    # ROLE
    # -----------------------------------------------------

    role = user.get(
        "role",
        "user",
    )

    # -----------------------------------------------------
    # OPTIONAL SECOND FACTOR
    # -----------------------------------------------------
    # Two-step verification remains optional for ordinary accounts. Privileged
    # administrators/directors are required to enroll before any access token is issued.
    actual_user_id = str(user.get("_id") or user.get("id") or user.get("user_id") or "").strip()
    mfa_enabled = user.get("mfa_enabled") is True and bool(user.get("mfa_secret_enc"))

    from backend.mfa_routes import _requires_privileged_mfa
    try:
        is_privileged_account = _requires_privileged_mfa(user)
    except Exception:
        return jsonify(
            success=False,
            code="mfa_role_check_unavailable",
            message="We could not verify administrative role security. Please retry sign-in.",
        ), 503

    if is_privileged_account and not mfa_enabled:
        from backend.mfa_routes import _challenge_token
        try:
            enrollment_token = _challenge_token(user, "mfa_enrollment")
        except Exception:
            return jsonify(
                success=False,
                code="mfa_enrollment_unavailable",
                message="Authenticator enrollment is required, but the security challenge could not be created. Try again.",
            ), 503
        return jsonify(
            success=True,
            authenticated=False,
            mfa_required=True,
            mfa_setup_required=True,
            challenge_token=enrollment_token,
            expires_in=300,
            role=role,
            message="This privileged account must enable an authenticator before it can access RevelaCode.",
        ), 200

    if mfa_enabled:
        # The device credential is an opaque secret issued after a successful
        # MFA challenge. The server stores only its hash; device labels and
        # User-Agent strings are informational and never establish trust.
        from backend.mfa_routes import TRUSTED_DEVICE_DAYS, trusted_device_matches
        presented_device_token = str(
            data.get("trusted_device_token")
            or request.headers.get("X-Revela-Trusted-Device")
            or request.cookies.get("revela_trusted_device")
            or ""
        ).strip()
        if trusted_device_matches(user, presented_device_token):
            trusted_token = create_access_token(user, mfa_verified=True)
            trusted_redirect = "/dashboard"
            if str(role or "").strip().casefold() in PLATFORM_ADMIN_ROLES:
                trusted_redirect = "/admin/dashboard"
            elif str(role or "").strip().casefold() in {"support", "support_admin"}:
                trusted_redirect = "/support/dashboard"
            return jsonify(
                success=True,
                userId=actual_user_id,
                id=actual_user_id,
                contact=user.get("contact", ""),
                username=user.get("username", ""),
                full_name=user.get("full_name", ""),
                role=role,
                redirect=trusted_redirect,
                access_token=trusted_token,
                token_type="Bearer",
                expires_in=JWT_EXPIRES_HOURS * 60 * 60,
                mfa_verified=True,
                trusted_device=True,
            ), 200

        challenge_id = secrets.token_urlsafe(32)
        issued_at = int(now().timestamp())
        challenge_payload = {
            "sub": actual_user_id,
            "user_id": actual_user_id,
            "purpose": "mfa_login",
            "jti": challenge_id,
            "iat": issued_at,
            "exp": issued_at + 300,
        }
        challenge_fields = {
            "mfa_challenge_id": challenge_id,
            "mfa_challenge_purpose": "mfa_login",
            "mfa_challenge_attempts": 0,
        }
        if MONGO_AVAILABLE and users_col is not None:
            user_query = (
                {"_id": user["_id"]}
                if user.get("_id") is not None
                else {"$or": [{"id": actual_user_id}, {"user_id": actual_user_id}, {"contact": contact}]}
            )
            users_col.update_one(user_query, {"$set": challenge_fields})
            user = users_col.find_one(user_query) or {**user, **challenge_fields}
        else:
            user.update(challenge_fields)
            save_user_to_file(user)

        # Email is offered as an alternative factor when the account has an
        # email address. A delivery outage must not disable the authenticator path.
        email_available = False
        try:
            from backend.mfa_routes import _issue_email_mfa_code
            email_available = _issue_email_mfa_code(user)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Could not send sign-in MFA email")

        challenge_token = jwt.encode(
            challenge_payload,
            JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        return jsonify(
            success=True,
            mfa_required=True,
            mfa_setup_required=False,
            challenge_token=challenge_token,
            expires_in=300,
            trusted_device_required=True,
            trusted_device_days=TRUSTED_DEVICE_DAYS,
            email_available=email_available,
            available_methods=(["totp", "email"] if email_available else ["totp"]),
            message="This device is not trusted. Verify using your authenticator app or the code sent to your email.",
        ), 200

    # -----------------------------------------------------
    # REDIRECT
    # -----------------------------------------------------

    redirect = "/dashboard"

    if str(role or "").strip().casefold() in PLATFORM_ADMIN_ROLES:

        redirect = "/admin/dashboard"
        # Platform admin browser APIs use the current-role JWT path. API keys
        # remain server-side for trusted server-to-server integrations only.

    elif str(role or "").strip().casefold() in {"support", "support_admin"}:

        redirect = "/support/dashboard"

    # -----------------------------------------------------
    # JWT
    # -----------------------------------------------------

    token = create_access_token(
        user
    )

    # -----------------------------------------------------
    # RESPONSE
    # -----------------------------------------------------

    return jsonify(
        success=True,

        # Canonical identity is the same ID used in the signed JWT subject.
        userId=str(user.get("_id") or user.get("id") or user.get("user_id") or ""),
        id=str(user.get("_id") or user.get("id") or user.get("user_id") or ""),

        contact=user.get(
            "contact",
            "",
        ),

        username=user.get("username", ""),

        full_name=user.get(
            "full_name",
            "",
        ),

        role=role,

        redirect=redirect,

        # All browser requests use the Bearer JWT; privileged API keys stay server-side.
        access_token=token,

        token_type="Bearer",

        expires_in=(
            JWT_EXPIRES_HOURS * 60 * 60
        ),
    ), 200