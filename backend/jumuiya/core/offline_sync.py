"""Bounded, authenticated batch ingestion for offline-first Jumuiya events.

Only append/create operations are accepted. Each event has a stable client
event_id and a unique server receipt. In-flight or uncertain events are never
blindly re-executed, preventing a retry from duplicating financial mutations.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from pymongo.errors import DuplicateKeyError
from flask import g, has_request_context

from backend.jumuiya.core.database import collection


RECEIPTS = "jumuiya_offline_sync_receipts"
MAX_BATCH_ITEMS = 100
MAX_ITEM_BYTES = 256 * 1024
_EVENT_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")
_DEVICE_ID = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")


class OfflineSyncValidationError(ValueError):
    pass


def _utcnow():
    return datetime.now(timezone.utc)


def _normalise_item(value: Any, device_id: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise OfflineSyncValidationError("Each sync item must be an object.")
    item = dict(value)
    event_id = str(item.get("event_id") or "").strip()
    if not _EVENT_ID.fullmatch(event_id):
        raise OfflineSyncValidationError("event_id must be a stable 1-160 character identifier.")
    module = str(item.get("module") or "").strip().lower()
    entity = str(item.get("entity") or "").strip().lower()
    operation = str(item.get("operation") or "create").strip().lower()
    if module not in {"elimu", "biashara", "shamba"}:
        raise OfflineSyncValidationError("This offline sync batch contains an unsupported module.")
    if not entity or len(entity) > 64:
        raise OfflineSyncValidationError("entity is required and must be at most 64 characters.")
    if operation not in {"create", "append", "adjust", "update"}:
        raise OfflineSyncValidationError("Only create, append, adjust and update operations are accepted.")
    record = item.get("record")
    if not isinstance(record, Mapping):
        raise OfflineSyncValidationError("record must be a JSON object.")
    try:
        raw = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise OfflineSyncValidationError("record must contain JSON-compatible values.") from error
    if len(raw) > MAX_ITEM_BYTES:
        raise OfflineSyncValidationError("A sync record exceeds the 256 KB limit.")
    version = item.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise OfflineSyncValidationError("version must be a positive integer.")
    business_id = str(item.get("business_id") or "").strip()[:180]
    record_id = str(item.get("record_id") or record.get("id") or record.get("_id") or "").strip()[:180]
    if operation == "update" and not record_id:
        raise OfflineSyncValidationError("record_id is required for update events.")
    updated_at = str(item.get("updated_at") or "").strip()
    if len(updated_at) > 64:
        raise OfflineSyncValidationError("updated_at exceeds the supported length.")
    return {
        "event_id": event_id,
        "module": module,
        "entity": entity,
        "operation": operation,
        "record": dict(record),
        "record_id": record_id,
        "business_id": business_id,
        "device_id": device_id,
        "version": version,
        "updated_at": updated_at or _utcnow().isoformat(),
    }


def _fingerprint(item: Mapping[str, Any]) -> str:
    payload = json.dumps(
        {key: item[key] for key in ("module", "entity", "operation", "record", "record_id", "business_id", "device_id", "version", "updated_at")},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _apply_event(user_id: str, item: Mapping[str, Any]) -> Any:
    module = item["module"]
    entity = item["entity"]
    operation = item["operation"]
    record = dict(item["record"])

    if module == "elimu":
        from backend.jumuiya.elimu import schemas, services
        from backend.jumuiya.elimu.permissions import authorize

        permissions = {
            "student": ("students.create", schemas.student_payload, services.create_student),
            "fee": ("fees.create", schemas.fee_payload, services.create_fee),
            "attendance": ("attendance.create", schemas.attendance_payload, services.mark_attendance),
            "assessment": ("assessments.create", schemas.assessment_payload, services.create_assessment),
        }
        if entity == "student" and operation == "update":
            authorize(user_id, "students.update")
            return services.update_student(user_id, item["record_id"], schemas.student_payload(record))
        if entity not in permissions or operation not in {"create", "append"}:
            raise OfflineSyncValidationError("Unsupported Elimu offline entity or operation.")
        permission, validator, service = permissions[entity]
        authorize(user_id, permission)
        return service(user_id, validator(record))

    if module == "biashara":
        from backend.jumuiya.biashara import schemas, services

        # The selected business ID is untrusted input; _require_business still
        # resolves membership, role and verification before the domain write.
        if has_request_context():
            g.jumuiya_offline_business_id = item.get("business_id") or None

        if entity == "product" and operation == "create":
            return services.create_product(user_id, schemas.product_payload(record))
        if entity == "product" and operation == "update":
            if "stock_quantity" in record:
                raise OfflineSyncValidationError(
                    "Stock quantity cannot be overwritten during offline product updates; use an add/remove inventory movement."
                )
            return services.update_product(user_id, item["record_id"], schemas.product_payload(record, partial=True))
        if entity == "inventory" and operation in {"append", "adjust"}:
            payload = schemas.inventory_payload(record)
            # An offline client may append stock movements; it may not replace
            # a stock balance with a stale snapshot.
            if payload.get("movement_type") not in {"add", "remove"}:
                raise OfflineSyncValidationError("Offline stock sync permits add/remove movements only; set is forbidden.")
            product_id = str(record.get("product_id") or "").strip()
            if not product_id:
                raise OfflineSyncValidationError("product_id is required for an inventory movement.")
            return services.inventory_adjustment(user_id, product_id, payload)
        if entity == "sale" and operation in {"create", "append"}:
            return services.record_sale(user_id, schemas.sale_payload(record))
        if entity == "expense" and operation in {"create", "append"}:
            return services.create_expense(user_id, schemas.expense_payload(record))
        raise OfflineSyncValidationError("Unsupported Biashara offline entity or operation.")

    if module == "shamba":
        from backend.jumuiya.shamba import schemas, services
        from backend.jumuiya.shamba import operations

        farm_id = str(record.pop("farm_id", "") or "").strip()
        if not farm_id:
            raise OfflineSyncValidationError("farm_id is required for Shamba offline records.")

        if entity == "plot" and operation == "create":
            return operations.create_plot_record(user_id, farm_id, record)
        if entity == "plot" and operation == "update":
            return operations.update_plot_record(user_id, farm_id, item["record_id"], record)
        if entity == "crop" and operation == "create":
            return services.create_crop(user_id, farm_id, schemas.crop_payload(record))
        if entity == "crop" and operation == "update":
            return services.update_crop(user_id, farm_id, item["record_id"], schemas.crop_payload(record))
        if entity == "crop_lifecycle" and operation in {"create", "append"}:
            crop_id = str(record.get("crop_id") or "").strip()
            if not crop_id:
                raise OfflineSyncValidationError("crop_id is required for a crop lifecycle event.")
            return operations.record_crop_lifecycle(user_id, farm_id, crop_id, record)
        if entity == "livestock_group" and operation == "create":
            return operations.create_livestock_group_record(user_id, farm_id, record)
        if entity == "livestock_group" and operation == "update":
            return operations.update_livestock_group_record(user_id, farm_id, item["record_id"], record)
        if entity == "livestock_animal" and operation in {"create", "append"}:
            group_id = str(record.get("group_id") or "").strip()
            if not group_id:
                raise OfflineSyncValidationError("group_id is required for an individual livestock animal.")
            # Keep the farm reference in the animal payload as well as the
            # separately authorised farm scope passed to the service.
            record["farm_id"] = farm_id
            return operations.create_livestock_animal_record(user_id, farm_id, group_id, record)
        if entity == "livestock_reproduction" and operation in {"create", "append"}:
            group_id = str(record.get("group_id") or "").strip()
            if not group_id:
                raise OfflineSyncValidationError("group_id is required for livestock reproduction.")
            return operations.create_animal_reproduction_record(user_id, farm_id, group_id, record)
        if entity == "livestock_production" and operation in {"create", "append"}:
            group_id = str(record.get("group_id") or "").strip()
            if not group_id:
                raise OfflineSyncValidationError("group_id is required for livestock production.")
            return operations.create_livestock_production_record(user_id, farm_id, group_id, record)
        if entity == "veterinary_record" and operation in {"create", "append"}:
            group_id = str(record.get("group_id") or "").strip()
            if not group_id:
                raise OfflineSyncValidationError("group_id is required for veterinary records.")
            return operations.create_veterinary_record(user_id, farm_id, group_id, record)
        if entity == "farm_task" and operation == "create":
            return operations.create_farm_task_record(user_id, farm_id, record)
        if entity == "farm_task" and operation == "update":
            return operations.update_farm_task_record(user_id, farm_id, item["record_id"], record)
        if entity == "farm_ledger" and operation in {"create", "append"}:
            return operations.create_farm_ledger_record(user_id, farm_id, record)
        if entity == "soil_test" and operation in {"create", "append"}:
            return services.create_soil_test(user_id, farm_id, schemas.soil_test_payload(record))
        if entity == "activity" and operation in {"create", "append"}:
            return services.create_activity(user_id, farm_id, schemas.activity_payload(record))
        if entity == "harvest" and operation in {"create", "append"}:
            return services.create_harvest(user_id, farm_id, schemas.harvest_payload(record))
        raise OfflineSyncValidationError("Unsupported Shamba offline entity or operation.")

    raise OfflineSyncValidationError("Unsupported offline sync module.")


def _result_reference(result: Any) -> str | None:
    if not isinstance(result, Mapping):
        return None
    for key in ("id", "_id", "student_id", "fee_id", "assessment_id", "crop_id", "harvest_id"):
        value = result.get(key)
        if value is not None:
            return str(value)
    for child_key in ("product", "movement", "sale", "expense", "crop", "harvest"):
        child = result.get(child_key)
        if isinstance(child, Mapping):
            for key in ("id", "_id"):
                if child.get(key) is not None:
                    return str(child[key])
    return None


def _replay_or_claim(user_id: str, item: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    receipts = collection(RECEIPTS)
    query = {"user_id": str(user_id), "event_id": item["event_id"]}
    fingerprint = _fingerprint(item)
    existing = receipts.find_one(query)
    if existing:
        if existing.get("fingerprint") != fingerprint:
            return "conflict", {"code": "event_id_reused", "message": "event_id was already used with a different payload."}
        state = existing.get("status")
        if state == "completed":
            return "replayed", {"event_id": item["event_id"], "record_id": existing.get("record_id")}
        if state == "processing":
            return "processing", {"event_id": item["event_id"]}
        return "failed", {"event_id": item["event_id"], "code": "previous_attempt_not_replayed", "message": "The earlier attempt was not completed. It was not re-executed to avoid duplicating a write."}
    receipt = {
        **query,
        "module": item["module"],
        "entity": item["entity"],
        "business_id": item.get("business_id") or None,
        "device_id": item["device_id"],
        "client_version": item["version"],
        "client_updated_at": item["updated_at"],
        "fingerprint": fingerprint,
        "status": "processing",
        "created_at": _utcnow(),
        "updated_at": _utcnow(),
    }
    try:
        receipts.insert_one(receipt)
    except DuplicateKeyError:
        # Another request claimed this event between find and insert.
        return _replay_or_claim(user_id, item)
    return "claimed", None


def ingest_offline_batch(user_id: str, device_id: str, values: Any) -> dict[str, Any]:
    if not user_id:
        raise PermissionError("Authentication is required.")
    device_id = str(device_id or "").strip()
    if not _DEVICE_ID.fullmatch(device_id):
        raise OfflineSyncValidationError("device_id must be a stable 1-160 character identifier.")
    if not isinstance(values, list) or not values:
        raise OfflineSyncValidationError("items must be a non-empty array.")
    if len(values) > MAX_BATCH_ITEMS:
        raise OfflineSyncValidationError(f"At most {MAX_BATCH_ITEMS} events may be sent in one batch.")

    results: list[dict[str, Any]] = []
    for raw in values:
        try:
            item = _normalise_item(raw, device_id)
        except OfflineSyncValidationError as error:
            results.append({"status": "rejected", "message": str(error)})
            continue

        claim, prior = _replay_or_claim(str(user_id), item)
        if claim == "replayed":
            results.append({"status": "completed", "replayed": True, **(prior or {})})
            continue
        if claim == "processing":
            results.append({"status": "processing", **(prior or {})})
            continue
        if claim == "failed":
            results.append({"status": "failed", **(prior or {})})
            continue
        if claim == "conflict":
            results.append({"status": "rejected", **(prior or {})})
            continue

        try:
            result = _apply_event(str(user_id), item)
            record_id = _result_reference(result)
            collection(RECEIPTS).update_one(
                {"user_id": str(user_id), "event_id": item["event_id"], "fingerprint": _fingerprint(item)},
                {"$set": {"status": "completed", "record_id": record_id, "completed_at": _utcnow(), "updated_at": _utcnow()}},
            )
            results.append({"event_id": item["event_id"], "status": "completed", "record_id": record_id})
        except Exception as error:
            status_code = getattr(error, "status_code", None)
            message = str(error).strip()[:300] or "The server could not apply this offline event."
            collection(RECEIPTS).update_one(
                {"user_id": str(user_id), "event_id": item["event_id"], "fingerprint": _fingerprint(item)},
                {"$set": {"status": "failed", "error_code": getattr(error, "code", None), "error_message": message, "http_status": status_code, "updated_at": _utcnow()}},
            )
            results.append({"event_id": item["event_id"], "status": "failed", "message": message})

    return {
        "device_id": device_id,
        "received": len(values),
        "completed": sum(item.get("status") == "completed" for item in results),
        "processing": sum(item.get("status") == "processing" for item in results),
        "failed": sum(item.get("status") == "failed" for item in results),
        "rejected": sum(item.get("status") == "rejected" for item in results),
        "results": results,
    }


def event_status(user_id: str, event_id: str) -> dict[str, Any] | None:
    row = collection(RECEIPTS).find_one({"user_id": str(user_id), "event_id": str(event_id)})
    if not row:
        return None
    return {
        "event_id": row.get("event_id"),
        "module": row.get("module"),
        "entity": row.get("entity"),
        "status": row.get("status"),
        "record_id": row.get("record_id"),
        "error_code": row.get("error_code"),
        "error_message": row.get("error_message"),
    }
