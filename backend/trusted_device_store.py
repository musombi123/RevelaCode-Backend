"""Storage-only helpers for trusted-device records.

Kept independent of MFA crypto modules so account administration and password
reset routes can revoke remembered devices without importing TOTP dependencies.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone


def revoke_all_trusted_devices(user: dict, reason: str = "security_change", *, db=None, users_collection=None) -> int:
    user_id = str(user.get("_id") or user.get("id") or user.get("user_id") or "").strip()
    now = datetime.now(timezone.utc)
    database = db
    if database is None and users_collection is not None:
        database = users_collection.database

    revoked_count = 0
    if database is not None:
        devices = database.get_collection("trusted_devices")
        result = devices.update_many(
            {"user_id": user_id, "revoked_at": None},
            {"$set": {"revoked_at": now, "token_hash": ""}},
        )
        revoked_count = int(getattr(result, "modified_count", 0) or 0)

    legacy = user.get("mfa_trusted_devices")
    if isinstance(legacy, list):
        updated = [
            {**item, "revoked_at": now.isoformat(), "token_hash": ""}
            if isinstance(item, dict) and not item.get("revoked_at")
            else item
            for item in legacy
        ]
        user["mfa_trusted_devices"] = updated
        if users_collection is not None:
            query = {"_id": user["_id"]} if user.get("_id") is not None else {"id": user_id}
            users_collection.update_one(query, {"$set": {"mfa_trusted_devices": updated}})

    logging.getLogger(__name__).warning(
        "trusted_devices_revoked_all user_id=%s reason=%s count=%s",
        user_id, reason, revoked_count,
    )
    return revoked_count
