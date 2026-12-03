"""Free, first-party TOTP MFA for the existing RevelaCode identity system.

Secrets are encrypted at rest; ordinary API access tokens are never issued until
an enrolled user's login challenge has been satisfied.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import jwt
from cryptography.fernet import Fernet, InvalidToken
from flask import Blueprint, jsonify, request
from werkzeug.security import check_password_hash

from backend import auth_gate as auth
from backend.email_service import send_security_notice, send_verification_email

try:
    import qrcode
except ImportError:  # The manual secret entry route remains usable without QR support.
    qrcode = None

mfa_bp = Blueprint("mfa_bp", __name__)
MFA_ISSUER = "RevelaCode"
CHALLENGE_SECONDS = 300
MAX_CHALLENGE_ATTEMPTS = 5
RECOVERY_CODE_COUNT = 10
# RFC 6238 defaults used by Google Authenticator, Microsoft Authenticator,
# Aegis and other standards-compliant TOTP clients.
TOTP_PERIOD_SECONDS = 30
TOTP_VALID_WINDOW = 1


class MfaFailure(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _fernet() -> Fernet:
    # Use a dedicated long-lived key in deployment. JWT_SECRET is a compatibility
    # fallback so existing environments can adopt MFA without an extra paid service.
    source = (os.getenv("MFA_ENCRYPTION_KEY") or auth.JWT_SECRET or "").encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(source).digest())
    return Fernet(key)


def _encrypt_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("ascii")).decode("ascii")


def _decrypt_secret(ciphertext: str | None) -> str | None:
    if not ciphertext:
        return None
    try:
        return _fernet().decrypt(str(ciphertext).encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, UnicodeError):
        return None


def _new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at(secret: str, timestamp: float | None = None) -> str:
    # Authenticator secrets are Base32. Padding is optional in otpauth URIs,
    # so restore it before decoding.
    normalized_secret = str(secret or "").strip().replace(" ", "").upper()
    padded = normalized_secret + ("=" * ((8 - len(normalized_secret) % 8) % 8))
    key = base64.b32decode(padded, casefold=True)
    counter = int((time.time() if timestamp is None else timestamp) // TOTP_PERIOD_SECONDS)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def _verify_totp(secret: str, submitted: str) -> bool:
    # Preserve leading zeroes and tolerate common copy/paste formatting from
    # authenticator apps, without accepting arbitrary punctuation or lengths.
    code = "".join(str(submitted or "").split()).replace("-", "")
    if len(code) != 6 or not all("0" <= char <= "9" for char in code):
        return False
    if not secret:
        return False

    now = time.time()
    # TOTP is time-based; accept the current 30-second step and one adjacent
    # step on either side for normal phone/server clock skew.
    try:
        for offset in range(-TOTP_VALID_WINDOW, TOTP_VALID_WINDOW + 1):
            candidate = _totp_at(secret, now + offset * TOTP_PERIOD_SECONDS)
            if hmac.compare_digest(candidate, code):
                return True
    except (ValueError, TypeError, base64.binascii.Error):
        # Corrupt or legacy malformed secrets must fail closed, not turn a
        # valid login challenge into an internal-server error.
        return False
    return False


def _recovery_normalize(code: str) -> str:
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def _recovery_hash(code: str) -> str:
    pepper = hashlib.sha256((auth.JWT_SECRET + ":revelacode-recovery").encode("utf-8")).digest()
    normalized = _recovery_normalize(code).encode("ascii", errors="ignore")
    return hashlib.sha256(pepper + b":" + normalized).hexdigest()


def _new_recovery_codes() -> tuple[list[str], list[str]]:
    visible, stored = [], []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = secrets.token_hex(10).upper()
        visible.append("-".join(raw[i:i + 4] for i in range(0, len(raw), 4)))
        stored.append(_recovery_hash(raw))
    return visible, stored


def _user_id(user: dict) -> str:
    return str(user.get("_id") or user.get("id") or user.get("user_id") or "").strip()


PRIVILEGED_ACCOUNT_ROLES = frozenset({
    "admin", "platform_admin", "super_admin", "revelacode_admin",
    "owner", "director", "principal", "school_admin", "school_owner",
    "school_director",
})
PRIVILEGED_SCHOOL_ROLES = ["owner", "principal", "director", "school_admin"]


def _requires_privileged_mfa(user: dict) -> bool:
    raw_roles = user.get("roles")
    if isinstance(raw_roles, str):
        raw_roles = [raw_roles]
    roles = {
        str(value).strip().casefold()
        for value in (raw_roles if isinstance(raw_roles, (list, tuple, set)) else [])
        if str(value or "").strip()
    }
    roles.add(str(user.get("role") or "").strip().casefold())
    if roles.intersection(PRIVILEGED_ACCOUNT_ROLES):
        return True

    # School administrative roles are stored on the tenant membership,
    # not necessarily on the user's global account profile.
    if auth.MONGO_AVAILABLE:
        user_id = _user_id(user)
        try:
            from backend.jumuiya.core.database import collection
            membership = collection("jumuiya_elimu_school_members").find_one({
                "user_id": user_id,
                "status": "active",
                "role": {"$in": PRIVILEGED_SCHOOL_ROLES},
            })
            return bool(membership)
        except Exception as exc:
            raise MfaFailure(
                "privileged_role_lookup_unavailable",
                "We could not verify administrative role security. Retry sign-in.",
                503,
            ) from exc
    return False


def _query_for_user(user: dict) -> dict:
    raw_id = user.get("_id")
    if raw_id is not None:
        return {"_id": raw_id}
    uid = _user_id(user)
    return {"$or": [{"id": uid}, {"user_id": uid}, {"contact": user.get("contact", "")}]}


def _lookup_user(user_id: str) -> dict | None:
    if not user_id:
        return None
    if auth.MONGO_AVAILABLE and auth.users_col is not None:
        try:
            user = None
            if auth.ObjectId.is_valid(user_id):
                user = auth.users_col.find_one({"_id": auth.ObjectId(user_id)})
            if user is None:
                user = auth.users_col.find_one({"$or": [{"id": user_id}, {"user_id": user_id}]})
            return user
        except Exception as exc:
            raise MfaFailure("user_lookup_unavailable", "Account security is temporarily unavailable.", 503) from exc

    try:
        for record in auth.load_users_file().values():
            if isinstance(record, dict) and _user_id(record) == user_id:
                return record
    except Exception as exc:
        raise MfaFailure("user_lookup_unavailable", "Account security is temporarily unavailable.", 503) from exc
    return None


def _save_user(user: dict, fields: dict | None = None, unset: list[str] | None = None) -> dict:
    fields = fields or {}
    unset = unset or []
    try:
        if auth.MONGO_AVAILABLE and auth.users_col is not None:
            update: dict = {}
            if fields:
                update["$set"] = fields
            if unset:
                update["$unset"] = {key: "" for key in unset}
            if update:
                auth.users_col.update_one(_query_for_user(user), update)
                fresh = auth.users_col.find_one(_query_for_user(user))
                return fresh or {**user, **fields}
            return user

        for key, value in fields.items():
            user[key] = value
        for key in unset:
            user.pop(key, None)
        auth.save_user_to_file(user)
        return user
    except MfaFailure:
        raise
    except Exception as exc:
        raise MfaFailure("security_update_unavailable", "Could not save the account security change.", 503) from exc


def _bearer_token() -> str:
    value = (request.headers.get("Authorization") or "").strip()
    if not value.lower().startswith("bearer "):
        raise MfaFailure("authentication_required", "Sign in to manage account security.", 401)
    token = value[7:].strip()
    if not token:
        raise MfaFailure("authentication_required", "Sign in to manage account security.", 401)
    return token


def _decode_token(token: str, expected_purpose: str | None = None) -> dict:
    try:
        claims = jwt.decode(
            token,
            auth.JWT_SECRET,
            algorithms=[auth.JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise MfaFailure("token_expired", "This security session has expired. Sign in again.", 401) from exc
    except jwt.InvalidTokenError as exc:
        raise MfaFailure("invalid_token", "This security session is invalid.", 401) from exc

    purpose = claims.get("purpose")
    if expected_purpose is None and purpose is not None:
        raise MfaFailure("full_session_required", "Complete the sign-in verification before continuing.", 401)
    if expected_purpose is not None and purpose != expected_purpose:
        raise MfaFailure("invalid_challenge", "The verification challenge is invalid.", 401)
    return claims


def _current_user() -> tuple[dict, dict]:
    claims = _decode_token(_bearer_token())
    user_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
    user = _lookup_user(user_id)
    if not user or _user_id(user) != user_id:
        raise MfaFailure("user_not_found", "The account could not be found.", 401)
    if int(claims.get("token_version") or 0) != int(user.get("token_version") or 0):
        raise MfaFailure("session_revoked", "This session has been revoked. Sign in again.", 401)
    status = str(user.get("status") or "active").casefold()
    if user.get("is_active") is False or status in {"inactive", "disabled", "suspended", "blocked", "banned", "deleted", "revoked", "locked"}:
        raise MfaFailure("account_inactive", "This account is not active.", 403)
    return user, claims


def _challenge_user(token: str, purpose: str) -> tuple[dict, dict]:
    claims = _decode_token(token, purpose)
    user_id = str(claims.get("sub") or "").strip()
    jti = str(claims.get("jti") or "").strip()
    user = _lookup_user(user_id)
    if not user or _user_id(user) != user_id or not jti:
        raise MfaFailure("invalid_challenge", "The verification challenge is invalid.", 401)
    if (
        user.get("mfa_challenge_id") != jti
        or user.get("mfa_challenge_purpose") != purpose
    ):
        raise MfaFailure("challenge_used", "This verification challenge has already been used. Sign in again.", 401)
    attempts = int(user.get("mfa_challenge_attempts") or 0)
    if attempts >= MAX_CHALLENGE_ATTEMPTS:
        _save_user(user, unset=["mfa_challenge_id", "mfa_challenge_purpose", "mfa_challenge_attempts", "mfa_email_code_hash", "mfa_email_code_expires_at", "mfa_email_code_sent_at"])
        raise MfaFailure("too_many_attempts", "Too many incorrect codes. Sign in again to retry.", 429)
    return user, claims


def _challenge_token(user: dict, purpose: str) -> str:
    uid = _user_id(user)
    if not uid:
        raise MfaFailure("invalid_user_identity", "This account has no valid identity.", 500)
    jti = secrets.token_urlsafe(32)
    issued = int(time.time())
    payload = {
        "sub": uid,
        "user_id": uid,
        "purpose": purpose,
        "jti": jti,
        "iat": issued,
        "exp": issued + CHALLENGE_SECONDS,
    }
    _save_user(user, {
        "mfa_challenge_id": jti,
        "mfa_challenge_purpose": purpose,
        "mfa_challenge_attempts": 0,
    })
    return jwt.encode(payload, auth.JWT_SECRET, algorithm=auth.JWT_ALGORITHM)


def _record_failed_attempt(user: dict) -> None:
    attempts = int(user.get("mfa_challenge_attempts") or 0) + 1
    fields = {"mfa_challenge_attempts": attempts}
    unset = []
    if attempts >= MAX_CHALLENGE_ATTEMPTS:
        unset = ["mfa_challenge_id", "mfa_challenge_purpose", "mfa_challenge_attempts", "mfa_email_code_hash", "mfa_email_code_expires_at", "mfa_email_code_sent_at"]
    _save_user(user, fields if not unset else {}, unset=unset)



try:
    TRUSTED_DEVICE_DAYS = max(1, min(365, int(os.getenv("MFA_TRUSTED_DEVICE_DAYS", "90"))))
except (TypeError, ValueError):
    TRUSTED_DEVICE_DAYS = 90
MAX_TRUSTED_DEVICES = 10


def _trusted_devices_collection():
    """Mongo collection used for trusted-device credentials in production."""
    if not auth.MONGO_AVAILABLE:
        return None
    try:
        from backend.db import db
        return db.get_collection("trusted_devices")
    except Exception as exc:
        raise MfaFailure("trusted_devices_unavailable", "Account security is temporarily unavailable.", 503) from exc


def _trusted_device_hash(token: str) -> str:
    return hashlib.sha256(("revelacode-trusted-device:" + str(token)).encode("utf-8")).hexdigest()


def _is_native_client() -> bool:
    client = str((request.get_json(silent=True) or {}).get("client") or "").strip().lower()
    return client in {"android", "native"}


def _device_platform() -> str:
    if _is_native_client():
        return "android"
    agent = str(request.headers.get("User-Agent") or "").lower()
    if "android" in agent:
        return "android"
    if any(value in agent for value in ("iphone", "ipad", "ipod")):
        return "ios"
    return "web"


def _device_label() -> str:
    if _is_native_client():
        return "Android app"
    agent = str(request.headers.get("User-Agent") or "").strip()
    if not agent:
        return "Web browser"
    lowered = agent.lower()
    browser = (
        "Edge" if "edg/" in lowered else
        "Chrome" if "chrome/" in lowered else
        "Firefox" if "firefox/" in lowered else
        "Safari" if "safari/" in lowered else
        "Browser"
    )
    model = "Android" if "android" in lowered else "iPhone/iPad" if any(value in lowered for value in ("iphone", "ipad", "ipod")) else "Desktop"
    if "android" in lowered:
        for part in agent.split(";"):
            candidate = part.strip()
            if candidate.upper().startswith("SM-") or " BUILD/" in candidate.upper():
                model = candidate.split(" Build/")[0].split(" build/")[0].strip()
                break
    # Labels are descriptive only; user-agent strings never establish trust.
    return f"{model}, {browser}"[:120]


def _trusted_device_docs(user: dict) -> list[dict]:
    collection = _trusted_devices_collection()
    legacy = user.get("mfa_trusted_devices")
    legacy_devices = [item for item in legacy if isinstance(item, dict)] if isinstance(legacy, list) else []
    if collection is None:
        return legacy_devices

    stored = list(collection.find({"user_id": _user_id(user)}))
    stored_ids = {str(item.get("id") or "") for item in stored}
    # Keep pre-migration embedded records usable during a rolling deployment.
    # The migration moves these into the collection; no token is ever reissued.
    for item in legacy_devices:
        legacy_id = str(item.get("id") or "")
        if legacy_id and legacy_id not in stored_ids:
            stored.append({**item, "_legacy_embedded": True})
    return stored


def trusted_device_matches(user: dict, token: str | None) -> bool:
    """Validate a device credential and slide its expiry after successful login."""
    if not token or user.get("mfa_enabled") is not True:
        return False
    presented_hash = _trusted_device_hash(token)
    now_dt = datetime.now(timezone.utc)
    collection = _trusted_devices_collection()
    for device in _trusted_device_docs(user):
        stored_hash = str(device.get("token_hash") or "")
        if not stored_hash or not hmac.compare_digest(stored_hash, presented_hash):
            continue
        try:
            expiry = device.get("expires_at")
            if isinstance(expiry, str):
                expiry = datetime.fromisoformat(expiry)
            if expiry and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return False
        if not expiry or expiry <= now_dt or device.get("revoked_at"):
            return False
        next_expiry = now_dt + timedelta(days=TRUSTED_DEVICE_DAYS)
        if collection is not None and device.get("_id") is not None and not device.get("_legacy_embedded"):
            collection.update_one(
                {"_id": device["_id"], "user_id": _user_id(user), "token_hash": stored_hash},
                {"$set": {"last_used_at": now_dt, "expires_at": next_expiry}},
            )
        else:
            legacy_devices = user.get("mfa_trusted_devices")
            if isinstance(legacy_devices, list):
                for legacy_device in legacy_devices:
                    if isinstance(legacy_device, dict) and str(legacy_device.get("id") or "") == str(device.get("id") or ""):
                        legacy_device["last_used_at"] = now_dt.isoformat()
                        legacy_device["expires_at"] = next_expiry.isoformat()
                _save_user(user, {"mfa_trusted_devices": legacy_devices})
        import logging
        logging.getLogger(__name__).info("trusted_device_used user_id=%s device_id=%s", _user_id(user), device.get("id"))
        return True
    # Do not disclose whether the credential was unknown, expired or revoked.
    return False


def issue_trusted_device(user: dict) -> tuple[str, dict]:
    """Issue a 384-bit random token; persist only its SHA-256 digest."""
    raw_token = secrets.token_urlsafe(48)
    now_dt = datetime.now(timezone.utc)
    device = {
        "id": secrets.token_urlsafe(16),
        "user_id": _user_id(user),
        "token_hash": _trusted_device_hash(raw_token),
        "device_label": _device_label(),
        "platform": _device_platform(),
        "created_at": now_dt,
        "last_used_at": now_dt,
        "expires_at": now_dt + timedelta(days=TRUSTED_DEVICE_DAYS),
        "revoked_at": None,
        "last_ip": str(request.remote_addr or "")[:64] or None,
    }
    collection = _trusted_devices_collection()
    if collection is not None:
        collection.insert_one(dict(device))
        active = list(collection.find({"user_id": _user_id(user), "revoked_at": None}).sort("created_at", -1))
        for stale in active[MAX_TRUSTED_DEVICES:]:
            collection.update_one({"_id": stale["_id"]}, {"$set": {"revoked_at": now_dt, "token_hash": ""}})
    else:
        legacy = user.get("mfa_trusted_devices")
        devices = [item for item in legacy if isinstance(item, dict)] if isinstance(legacy, list) else []
        devices.append({**device, "created_at": now_dt.isoformat(), "last_used_at": now_dt.isoformat(), "expires_at": device["expires_at"].isoformat()})
        _save_user(user, {"mfa_trusted_devices": devices[-MAX_TRUSTED_DEVICES:]})
    import logging
    logging.getLogger(__name__).info("trusted_device_created user_id=%s device_id=%s platform=%s", _user_id(user), device["id"], device["platform"])
    return raw_token, device


def revoke_all_trusted_devices(user: dict, reason: str = "security_change") -> None:
    """Revoke every remembered device without deleting the audit records."""
    now_dt = datetime.now(timezone.utc)
    collection = _trusted_devices_collection()
    if collection is not None:
        collection.update_many(
            {"user_id": _user_id(user), "revoked_at": None},
            {"$set": {"revoked_at": now_dt, "token_hash": ""}},
        )
    legacy = user.get("mfa_trusted_devices")
    if isinstance(legacy, list):
        updated = [{**item, "revoked_at": now_dt.isoformat(), "token_hash": ""} if isinstance(item, dict) and not item.get("revoked_at") else item for item in legacy]
        _save_user(user, {"mfa_trusted_devices": updated})
    import logging
    logging.getLogger(__name__).warning("trusted_devices_revoked_all user_id=%s reason=%s", _user_id(user), reason)


def _notify_new_trusted_device(user: dict, device: dict) -> None:
    recipient = str(user.get("email") or user.get("contact") or "").strip()
    if "@" not in recipient:
        return
    message = (
        f"A new device was trusted on your RevelaCode account. "
        f"Device: {device.get('device_label') or 'Unknown device'}. "
        f"Time (UTC): {device.get('created_at')}. "
        f"IP address: {device.get('last_ip') or 'Unavailable'}. "
        f"This device is trusted for {TRUSTED_DEVICE_DAYS} days unless you revoke it."
    )
    try:
        send_security_notice(recipient, "New trusted device added to your RevelaCode account", "New trusted device", message)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Could not deliver new-device security notice")


def _current_trusted_token() -> str:
    return str(
        request.headers.get("X-Revela-Trusted-Device")
        or request.cookies.get("revela_trusted_device")
        or ""
    ).strip()


@mfa_bp.post("/api/auth/trust-device")
def trust_device():
    try:
        user, claims = _current_user()
        if claims.get("mfa_verified") is not True or user.get("mfa_enabled") is not True:
            raise MfaFailure("mfa_verification_required", "Complete two-step verification before trusting this device.", 403)
        raw_token, device = issue_trusted_device(user)
        _notify_new_trusted_device(user, device)
        response = jsonify(
            success=True,
            trusted=True,
            device={"id": device["id"], "device_label": device["device_label"], "platform": device["platform"], "expires_at": device["expires_at"].isoformat()},
            trusted_device_token=raw_token if _is_native_client() else None,
            trust_days=TRUSTED_DEVICE_DAYS,
        )
        if not _is_native_client():
            response.set_cookie(
                "revela_trusted_device", raw_token,
                max_age=TRUSTED_DEVICE_DAYS * 24 * 60 * 60,
                httponly=True, secure=True, samesite="None", path="/api/",
            )
        return response, 201
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.get("/api/auth/trusted-devices")
@mfa_bp.get("/api/auth/mfa/devices")
def mfa_trusted_devices():
    try:
        user, _ = _current_user()
        now_dt = datetime.now(timezone.utc)
        current_hash = _trusted_device_hash(_current_trusted_token()) if _current_trusted_token() else ""
        devices = []
        collection = _trusted_devices_collection()
        for item in _trusted_device_docs(user):
            if item.get("revoked_at"):
                continue
            try:
                expiry = item.get("expires_at")
                if isinstance(expiry, str):
                    expiry = datetime.fromisoformat(expiry)
                if expiry and expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                continue
            if not expiry or expiry <= now_dt:
                continue
            devices.append({
                "id": str(item.get("id") or item.get("_id") or ""),
                "label": str(item.get("device_label") or item.get("label") or "Trusted device"),
                "device_label": str(item.get("device_label") or item.get("label") or "Trusted device"),
                "platform": item.get("platform") or "web",
                "created_at": item.get("created_at").isoformat() if isinstance(item.get("created_at"), datetime) else item.get("created_at"),
                "last_used_at": item.get("last_used_at").isoformat() if isinstance(item.get("last_used_at"), datetime) else item.get("last_used_at"),
                "expires_at": expiry.isoformat(),
                "current_device": bool(current_hash and hmac.compare_digest(str(item.get("token_hash") or ""), current_hash)),
            })
        return jsonify(success=True, devices=devices, trust_days=TRUSTED_DEVICE_DAYS), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.delete("/api/auth/trusted-devices/<device_id>")
@mfa_bp.delete("/api/auth/mfa/devices/<device_id>")
def revoke_trusted_device(device_id: str):
    try:
        user, _ = _current_user()
        now_dt = datetime.now(timezone.utc)
        presented_token = _current_trusted_token()
        current_hash = _trusted_device_hash(presented_token) if presented_token else ""
        collection = _trusted_devices_collection()
        was_current = False
        existing = collection.find_one({"user_id": _user_id(user), "id": str(device_id)}) if collection is not None else None
        if existing is not None:
            if current_hash:
                was_current = hmac.compare_digest(str(existing.get("token_hash") or ""), current_hash)
            result = collection.update_one(
                {"_id": existing["_id"], "user_id": _user_id(user), "revoked_at": None},
                {"$set": {"revoked_at": now_dt, "token_hash": ""}},
            )
            found = result.modified_count > 0
        else:
            devices = user.get("mfa_trusted_devices")
            if not isinstance(devices, list):
                raise MfaFailure("device_not_found", "Trusted device not found.", 404)
            found = False
            updated = []
            for item in devices:
                if isinstance(item, dict) and hmac.compare_digest(str(item.get("id") or ""), str(device_id)):
                    if current_hash:
                        was_current = hmac.compare_digest(str(item.get("token_hash") or ""), current_hash)
                    item = {**item, "revoked_at": now_dt.isoformat(), "token_hash": ""}
                    found = True
                updated.append(item)
            if found:
                _save_user(user, {"mfa_trusted_devices": updated})
        if not found:
            raise MfaFailure("device_not_found", "Trusted device not found.", 404)
        import logging
        logging.getLogger(__name__).info("trusted_device_revoked user_id=%s device_id=%s", _user_id(user), device_id)
        response = jsonify(success=True, message="Trusted device revoked.")
        if was_current and request.cookies.get("revela_trusted_device"):
            response.delete_cookie("revela_trusted_device", path="/api/", secure=True, httponly=True, samesite="None")
        return response, 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.delete("/api/auth/trusted-devices")
def revoke_all_trusted_devices_endpoint():
    try:
        user, _ = _current_user()
        revoke_all_trusted_devices(user, "user_requested")
        response = jsonify(success=True, message="All trusted devices revoked.")
        if request.cookies.get("revela_trusted_device"):
            response.delete_cookie("revela_trusted_device", path="/api/", secure=True, httponly=True, samesite="None")
        return response, 200
    except MfaFailure as exc:
        return _error_response(exc)


def _email_mfa_recipient(user: dict) -> str:
    contact = str(user.get("contact") or "").strip()
    email = str(user.get("email") or "").strip()
    candidate = contact if "@" in contact else (email if user.get("email_verified") is True else "")
    if "@" not in candidate or "." not in candidate.rsplit("@", 1)[-1]:
        return ""
    return candidate


def _email_mfa_hash(code: str) -> str:
    return hmac.new(
        (auth.JWT_SECRET + ":revelacode-email-mfa").encode("utf-8"),
        str(code or "").encode("ascii", errors="ignore"),
        hashlib.sha256,
    ).hexdigest()


def _issue_email_mfa_code(user: dict) -> bool:
    recipient = _email_mfa_recipient(user)
    if not recipient:
        return False
    now_ts = time.time()
    last_sent = float(user.get("mfa_email_code_sent_at") or 0)
    existing_hash = str(user.get("mfa_email_code_hash") or "")
    existing_expiry = float(user.get("mfa_email_code_expires_at") or 0)
    # Reuse the still-live code during the resend cooldown rather than
    # sending a new email on every repeated password submission.
    if existing_hash and existing_expiry > now_ts and last_sent and now_ts - last_sent < 60:
        return True
    code = f"{secrets.randbelow(1_000_000):06d}"
    # Persist only a keyed hash. The plaintext code is sent once and never
    # returned in an API response or written to application logs.
    send_verification_email(recipient, code, purpose="mfa_login")
    _save_user(user, {
        "mfa_email_code_hash": _email_mfa_hash(code),
        "mfa_email_code_expires_at": now_ts + CHALLENGE_SECONDS,
        "mfa_email_code_sent_at": now_ts,
    })
    return True


def _verify_email_mfa_code(user: dict, code: str) -> bool:
    submitted = str(code or "").strip()
    if len(submitted) != 6 or not submitted.isdigit():
        return False
    stored = str(user.get("mfa_email_code_hash") or "")
    expires_at = float(user.get("mfa_email_code_expires_at") or 0)
    if not stored or expires_at < time.time():
        return False
    if not hmac.compare_digest(stored, _email_mfa_hash(submitted)):
        return False
    _save_user(user, unset=["mfa_email_code_hash", "mfa_email_code_expires_at", "mfa_email_code_sent_at"])
    return True


@mfa_bp.post("/api/auth/mfa/email/resend")
def mfa_email_resend():
    data = request.get_json(silent=True) or {}
    token = str(data.get("challenge_token") or "").strip()
    if not token:
        return jsonify(success=False, code="challenge_required", message="Sign-in verification has expired. Sign in again."), 400
    try:
        user, _ = _challenge_user(token, "mfa_login")
        recipient = _email_mfa_recipient(user)
        if not recipient:
            raise MfaFailure("email_mfa_unavailable", "There is no verified email address available for this account.", 400)
        last_sent = float(user.get("mfa_email_code_sent_at") or 0)
        remaining = int(60 - (time.time() - last_sent))
        if remaining > 0:
            raise MfaFailure("email_mfa_cooldown", f"Wait {remaining} seconds before requesting another email code.", 429)
        if not _issue_email_mfa_code(user):
            raise MfaFailure("email_mfa_unavailable", "Email verification is unavailable for this account.", 400)
        return jsonify(success=True, message="A new six-digit sign-in code has been sent to your account email.", expires_in=CHALLENGE_SECONDS), 200
    except MfaFailure as exc:
        return _error_response(exc)


def _consume_challenge(user: dict) -> dict:
    return _save_user(user, unset=["mfa_challenge_id", "mfa_challenge_purpose", "mfa_challenge_attempts", "mfa_email_code_hash", "mfa_email_code_expires_at", "mfa_email_code_sent_at"])


def _factor_match(user: dict, code: str) -> tuple[bool, int | None]:
    secret = _decrypt_secret(user.get("mfa_secret_enc"))
    if user.get("mfa_enabled") is True and secret and _verify_totp(secret, code):
        return True, None

    stored = user.get("mfa_recovery_code_hashes")
    if isinstance(stored, list):
        submitted_hash = _recovery_hash(code)
        for index, stored_hash in enumerate(stored):
            if isinstance(stored_hash, str) and hmac.compare_digest(stored_hash, submitted_hash):
                return True, index
    return False, None


def _consume_recovery_code(user: dict, index: int | None) -> dict:
    if index is None:
        return user
    hashes = list(user.get("mfa_recovery_code_hashes") or [])
    if not 0 <= index < len(hashes):
        raise MfaFailure("recovery_code_used", "That recovery code has already been used.", 401)

    # Mongo's conditional update makes the one-time guarantee atomic, even if
    # a client sends concurrent requests with the same recovery code.
    recovery_hash = hashes[index]
    if auth.MONGO_AVAILABLE and auth.users_col is not None:
        query = _query_for_user(user)
        query["mfa_recovery_code_hashes"] = recovery_hash
        try:
            result = auth.users_col.update_one(
                query,
                {"$pull": {"mfa_recovery_code_hashes": recovery_hash}},
            )
            if result.matched_count != 1:
                raise MfaFailure("recovery_code_used", "That recovery code has already been used.", 401)
            return auth.users_col.find_one(_query_for_user(user)) or {
                **user,
                "mfa_recovery_code_hashes": [value for value in hashes if value != recovery_hash],
            }
        except MfaFailure:
            raise
        except Exception as exc:
            raise MfaFailure("security_update_unavailable", "Could not update recovery codes.", 503) from exc

    hashes.pop(index)
    return _save_user(user, {"mfa_recovery_code_hashes": hashes})


def _make_otpauth_uri(user: dict, secret: str) -> str:
    label = str(user.get("contact") or user.get("email") or _user_id(user))
    issuer_label = quote(MFA_ISSUER, safe="")
    account_label = quote(f"{MFA_ISSUER}:{label}", safe=":")
    return (
        f"otpauth://totp/{account_label}?secret={secret}&issuer={issuer_label}"
        "&algorithm=SHA1&digits=6&period=30"
    )


def _qr_data_url(uri: str) -> str:
    if qrcode is None:
        return ""
    try:
        image = qrcode.make(uri)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        import base64 as _base64
        return "data:image/png;base64," + _base64.b64encode(buffer.getvalue()).decode("ascii")
    except ImportError:
        # Manual setup key and otpauth URI remain available without Pillow.
        return ""


def _require_password(user: dict, password: str) -> None:
    stored = user.get("password")
    if not password or not stored:
        raise MfaFailure("password_required", "Enter your current password to confirm this change.", 400)
    try:
        matches = check_password_hash(str(stored), str(password))
    except (ValueError, TypeError):
        matches = False
    if not matches:
        raise MfaFailure("invalid_password", "The current password is incorrect.", 401)


def _profile_redirect(user: dict) -> str:
    role = str(user.get("role") or "user").strip().casefold()
    if role in auth.PLATFORM_ADMIN_ROLES:
        return "/admin/dashboard"
    if role in {"support", "support_agent", "support_admin"}:
        return "/support/dashboard"
    return "/dashboard"


def _error_response(exc: MfaFailure):
    return jsonify(success=False, code=exc.code, message=exc.message), exc.status


@mfa_bp.before_app_request
def enforce_mfa_for_authenticated_api_requests():
    """Reject pre-MFA sessions after an account turns MFA on.

    Normal auth entry/challenge endpoints are exempt because they are the
    mechanism used to complete the second factor; protected application APIs
    are not. Invalid/expired tokens continue to be handled by each route's
    existing authentication guard.
    """
    if not request.path.startswith("/api/") or request.method == "OPTIONS":
        return None

    exempt_paths = {
        "/api/login", "/api/auth/login", "/api/register",
        "/api/request-code", "/api/verify", "/api/request-reset",
        "/api/verify-reset", "/api/reset-password",
        "/api/auth/mfa/login-verify", "/api/auth/mfa/email/resend", "/api/auth/mfa/setup",
        "/api/auth/mfa/enable",
    }
    if request.path in exempt_paths:
        return None

    authorization = (request.headers.get("Authorization") or "").strip()
    if not authorization.lower().startswith("bearer "):
        return None

    raw_token = authorization[7:].strip()
    if not raw_token:
        return None
    try:
        claims = jwt.decode(
            raw_token,
            auth.JWT_SECRET,
            algorithms=[auth.JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )
    except jwt.InvalidTokenError:
        # Keep error formatting in the route's existing auth guard.
        return None

    # Purpose-limited MFA challenges are not full API sessions.
    if claims.get("purpose") is not None:
        return None

    user_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
    if not user_id:
        return None
    try:
        user = _lookup_user(user_id)
    except MfaFailure:
        return jsonify(
            success=False,
            code="mfa_state_unavailable",
            message="We could not validate this session's security state. Please retry.",
        ), 503

    if user:
        account_status = str(user.get("status") or "active").strip().casefold()
        if user.get("is_active") is False or account_status in {"inactive", "disabled", "suspended", "blocked", "banned", "deleted", "revoked", "pending_invitation", "locked"}:
            return jsonify(success=False, authenticated=False, code="account_inactive", message="This account is not active."), 403
        if int(claims.get("token_version") or 0) != int(user.get("token_version") or 0):
            return jsonify(success=False, authenticated=False, code="session_revoked", message="This session has been revoked. Sign in again."), 401

    if user:
        try:
            privileged_mfa_required = _requires_privileged_mfa(user)
        except MfaFailure as exc:
            return jsonify(success=False, code=exc.code, message=exc.message), exc.status

        mfa_enabled = user.get("mfa_enabled") is True and bool(user.get("mfa_secret_enc"))
        if privileged_mfa_required and not mfa_enabled:
            return jsonify(
                success=False,
                authenticated=False,
                code="mfa_setup_required",
                message="This administrator/director account must enroll an authenticator before accessing protected APIs. Sign in again to begin enrollment.",
            ), 401
        if mfa_enabled and claims.get("mfa_verified") is not True:
            return jsonify(
                success=False,
                authenticated=False,
                code="mfa_required",
                message="This account now requires authenticator verification. Sign in again and complete the second step.",
            ), 401
    return None


@mfa_bp.get("/api/auth/mfa/status")
def mfa_status():
    try:
        user, _ = _current_user()
        enabled = user.get("mfa_enabled") is True and bool(user.get("mfa_secret_enc"))
        return jsonify(
            success=True,
            enabled=enabled,
            method="totp" if enabled else None,
            recovery_codes_remaining=len(user.get("mfa_recovery_code_hashes") or []) if enabled else 0,
            trust_days=TRUSTED_DEVICE_DAYS,
            email_available=bool(_email_mfa_recipient(user)),
            methods=(["totp", "email"] if enabled and _email_mfa_recipient(user) else (["totp"] if enabled else [])),
        ), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.post("/api/auth/mfa/setup")
def mfa_setup():
    data = request.get_json(silent=True) or {}
    try:
        challenge_token = str(data.get("challenge_token") or "").strip()
        is_enrollment_challenge = False
        if challenge_token:
            user, _ = _challenge_user(challenge_token, "mfa_enrollment")
            is_enrollment_challenge = True
        else:
            user, _ = _current_user()
            _require_password(user, str(data.get("password") or ""))

        if user.get("mfa_enabled") is True and user.get("mfa_secret_enc"):
            raise MfaFailure("mfa_already_enabled", "Authenticator verification is already enabled.", 409)

        secret = _new_secret()
        expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        _save_user(user, {
            "mfa_setup_secret_enc": _encrypt_secret(secret),
            "mfa_setup_expires_at": expires,
            "mfa_setup_issued_at": datetime.now(timezone.utc).isoformat(),
        })
        uri = _make_otpauth_uri(user, secret)
        return jsonify(
            success=True,
            secret=secret,
            otpauth_uri=uri,
            qr_code_data_url=_qr_data_url(uri),
            expires_in=600,
            method="totp",
            challenge_enrollment=is_enrollment_challenge,
        ), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.post("/api/auth/mfa/enable")
def mfa_enable():
    data = request.get_json(silent=True) or {}
    try:
        challenge_token = str(data.get("challenge_token") or "").strip()
        is_enrollment_challenge = False
        if challenge_token:
            user, _ = _challenge_user(challenge_token, "mfa_enrollment")
            is_enrollment_challenge = True
        else:
            user, _ = _current_user()

        expires_value = str(user.get("mfa_setup_expires_at") or "")
        try:
            expires = datetime.fromisoformat(expires_value)
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
        except ValueError:
            expires = datetime.min.replace(tzinfo=timezone.utc)

        secret = _decrypt_secret(user.get("mfa_setup_secret_enc"))
        if not secret or datetime.now(timezone.utc) >= expires:
            raise MfaFailure("setup_expired", "Authenticator setup expired. Start setup again.", 410)
        if not _verify_totp(secret, str(data.get("code") or "")):
            if is_enrollment_challenge:
                _record_failed_attempt(user)
            raise MfaFailure("invalid_code", "That authenticator code is incorrect. Check the code and try again.", 400)

        visible_codes, stored_codes = _new_recovery_codes()
        _save_user(user, {
            "mfa_enabled": True,
            "mfa_secret_enc": user["mfa_setup_secret_enc"],
            "mfa_enabled_at": datetime.now(timezone.utc).isoformat(),
            "mfa_recovery_code_hashes": stored_codes,
        }, unset=[
            "mfa_setup_secret_enc", "mfa_setup_expires_at", "mfa_setup_issued_at",
            "mfa_challenge_id", "mfa_challenge_purpose", "mfa_challenge_attempts",
        ])
        # For setup initiated from Account & Security, the password and new
        # authenticator code have both been verified in this session. Rotate
        # its JWT to a session that carries the verified-MFA claim. Privileged
        # enrollment via login challenge deliberately returns no access token.
        session_token = (
            auth.create_access_token(user, mfa_verified=True)
            if not is_enrollment_challenge
            else None
        )
        return jsonify(
            success=True,
            enabled=True,
            method="totp",
            recovery_codes=visible_codes,
            recovery_codes_remaining=len(visible_codes),
            access_token=session_token,
            token_type="Bearer" if session_token else None,
            expires_in=auth.JWT_EXPIRES_HOURS * 60 * 60 if session_token else None,
            sign_in_again=is_enrollment_challenge,
            message=(
                "Authenticator enabled. Sign in again and verify your first code."
                if is_enrollment_challenge
                else "Authenticator enabled. Save your recovery codes somewhere safe."
            ),
        ), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.post("/api/auth/mfa/login-verify")
def mfa_login_verify():
    data = request.get_json(silent=True) or {}
    token = str(data.get("challenge_token") or "").strip()
    code = str(data.get("code") or data.get("recovery_code") or "").strip()
    method = str(data.get("method") or "totp").strip().lower()
    if not token or not code:
        return jsonify(success=False, code="challenge_and_code_required", message="Enter your email or authenticator code."), 400
    if method not in {"email", "totp", "recovery"}:
        return jsonify(success=False, code="invalid_mfa_method", message="Choose email or authenticator verification."), 400

    try:
        user, _ = _challenge_user(token, "mfa_login")
        if method == "email":
            matched = _verify_email_mfa_code(user, code)
            recovery_index = None
            if not matched:
                # Recovery codes remain a safe fallback from either method.
                _, recovery_index = _factor_match({**user, "mfa_secret_enc": None}, code)
                matched = recovery_index is not None
        else:
            matched, recovery_index = _factor_match(user, code)
        if not matched:
            _record_failed_attempt(user)
            return jsonify(success=False, code="invalid_mfa_code", message="The verification code is incorrect or has expired."), 401

        if recovery_index is not None:
            user = _consume_recovery_code(user, recovery_index)
        _consume_challenge(user)

        access_token = auth.create_access_token(user, mfa_verified=True)
        # Verification establishes the session only. Trust is granted later,
        # after an explicit user choice through POST /api/auth/trust-device.
        return jsonify(
            success=True,
            userId=_user_id(user),
            id=_user_id(user),
            contact=user.get("contact", ""),
            username=user.get("username", ""),
            full_name=user.get("full_name") or user.get("fullName") or "",
            role=user.get("role", "user"),
            redirect=_profile_redirect(user),
            access_token=access_token,
            token_type="Bearer",
            expires_in=auth.JWT_EXPIRES_HOURS * 60 * 60,
            mfa_verified=True,
            # Preserve the legacy response keys; no credential is issued until
            # the user explicitly calls POST /api/auth/trust-device.
            trusted_device_token=None,
            trusted_device_expires_at=None,
            trusted_device_offer=True,
            trusted_device_days=TRUSTED_DEVICE_DAYS,
        ), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.post("/api/auth/mfa/disable")
def mfa_disable():
    data = request.get_json(silent=True) or {}
    try:
        user, _ = _current_user()
        if not (user.get("mfa_enabled") is True and user.get("mfa_secret_enc")):
            raise MfaFailure("mfa_not_enabled", "Authenticator verification is not enabled.", 409)
        _require_password(user, str(data.get("password") or ""))
        matched, recovery_index = _factor_match(user, str(data.get("code") or ""))
        if not matched:
            raise MfaFailure("invalid_mfa_code", "Enter a valid authenticator or recovery code.", 401)
        if recovery_index is not None:
            user = _consume_recovery_code(user, recovery_index)
        revoke_all_trusted_devices(user, "mfa_disabled")
        _save_user(user, {"mfa_enabled": False, "token_version": int(user.get("token_version") or 0) + 1}, unset=[
            "mfa_secret_enc", "mfa_enabled_at", "mfa_recovery_code_hashes",
            "mfa_setup_secret_enc", "mfa_setup_expires_at", "mfa_setup_issued_at",
        ])
        return jsonify(success=True, enabled=False, message="Authenticator verification has been disabled."), 200
    except MfaFailure as exc:
        return _error_response(exc)


@mfa_bp.post("/api/auth/mfa/recovery-codes")
def mfa_regenerate_recovery_codes():
    data = request.get_json(silent=True) or {}
    try:
        user, _ = _current_user()
        if not (user.get("mfa_enabled") is True and user.get("mfa_secret_enc")):
            raise MfaFailure("mfa_not_enabled", "Enable authenticator verification first.", 409)
        _require_password(user, str(data.get("password") or ""))
        matched, recovery_index = _factor_match(user, str(data.get("code") or ""))
        if not matched:
            raise MfaFailure("invalid_mfa_code", "Enter a valid authenticator or recovery code.", 401)
        if recovery_index is not None:
            user = _consume_recovery_code(user, recovery_index)

        visible_codes, stored_codes = _new_recovery_codes()
        _save_user(user, {"mfa_recovery_code_hashes": stored_codes})
        return jsonify(
            success=True,
            recovery_codes=visible_codes,
            recovery_codes_remaining=len(visible_codes),
            message="New recovery codes generated. Previous codes are no longer valid.",
        ), 200
    except MfaFailure as exc:
        return _error_response(exc)
