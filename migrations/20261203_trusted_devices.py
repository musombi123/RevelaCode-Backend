"""Create the dedicated trusted_devices collection and migrate legacy MFA records.

Run with: PYTHONPATH=. python migrations/20261203_trusted_devices.py
The migration is idempotent and never handles or stores raw trusted-device tokens.
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend.db import db


def migrate() -> dict:
    devices = db.get_collection("trusted_devices")
    devices.create_index([("user_id", 1), ("token_hash", 1)], name="trusted_device_user_token")
    devices.create_index([("user_id", 1), ("revoked_at", 1), ("expires_at", 1)], name="trusted_device_user_status")
    devices.create_index([("id", 1), ("user_id", 1)], name="trusted_device_id_user")

    migrated = 0
    skipped = 0
    for user in db.get_collection("users").find({"mfa_trusted_devices.0": {"$exists": True}}):
        user_id = str(user.get("_id") or user.get("id") or user.get("user_id") or "").strip()
        if not user_id:
            skipped += 1
            continue
        for legacy in user.get("mfa_trusted_devices") or []:
            if not isinstance(legacy, dict):
                skipped += 1
                continue
            token_hash = str(legacy.get("token_hash") or "").strip()
            device_id = str(legacy.get("id") or "").strip()
            if not token_hash or not device_id:
                skipped += 1
                continue
            if devices.find_one({"user_id": user_id, "id": device_id}):
                continue

            def as_datetime(value):
                if isinstance(value, datetime):
                    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
                if not value:
                    return None
                try:
                    parsed = datetime.fromisoformat(str(value))
                    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    return None

            created_at = as_datetime(legacy.get("created_at")) or datetime.now(timezone.utc)
            devices.insert_one({
                "id": device_id,
                "user_id": user_id,
                "token_hash": token_hash,
                "device_label": str(legacy.get("device_label") or legacy.get("label") or legacy.get("user_agent") or "Trusted device")[:160],
                "platform": str(legacy.get("platform") or ("android" if "android" in str(legacy.get("user_agent") or "").lower() else "web")),
                "created_at": created_at,
                "last_used_at": as_datetime(legacy.get("last_used_at")) or created_at,
                "expires_at": as_datetime(legacy.get("expires_at")),
                "revoked_at": as_datetime(legacy.get("revoked_at")),
                "last_ip": legacy.get("last_ip") or legacy.get("ip_address"),
                "migrated_from_embedded": True,
            })
            migrated += 1

    return {"migrated": migrated, "skipped": skipped}


if __name__ == "__main__":
    print(migrate())
