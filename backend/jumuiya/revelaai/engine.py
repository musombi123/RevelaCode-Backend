"""Deterministic, event-driven message generation for RevelaAI.

The engine never asks a user for a prompt. A domain event selects a reviewed
template and a bounded context payload personalises it. Delivery remains a
separate, policy-controlled concern; this module does not claim an SMS or
WhatsApp message was sent when no provider dispatcher is configured.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from string import Formatter
from typing import Any, Mapping

from backend.jumuiya.core.database import collection


OUTBOX = "jumuiya_revelaai_message_outbox"
PREFERENCES = "jumuiya_revelaai_automation_preferences"

# Template IDs are stable API identifiers. Do not silently rename them; older
# clients may keep event IDs in an offline queue.
TEMPLATES: dict[str, dict[str, str]] = {
    "elimu.fee.reminder_7d": {
        "module": "elimu", "title": "School fees due in 7 days",
        "body": "Hello {parent_name}, {student_name}'s school fee balance of KES {balance} is due on {due_date}. Please arrange payment before the due date. {school_name}",
    },
    "elimu.fee.reminder_3d": {
        "module": "elimu", "title": "School fees due in 3 days",
        "body": "Reminder: {student_name} has an outstanding school fee balance of KES {balance}, due on {due_date}. Thank you. {school_name}",
    },
    "elimu.fee.due_today": {
        "module": "elimu", "title": "School fees due today",
        "body": "Hello {parent_name}, the KES {balance} school fee balance for {student_name} is due today ({due_date}). Kindly make payment and share the receipt with the school. {school_name}",
    },
    "elimu.fee.overdue_3d": {
        "module": "elimu", "title": "Overdue school fees",
        "body": "Hello {parent_name}, the KES {balance} fee balance for {student_name} is now 3 days overdue. Please contact {school_name} if you need to confirm the account statement.",
    },
    "elimu.student.absent": {
        "module": "elimu", "title": "Student attendance update",
        "body": "{student_name} was marked absent from {school_name} on {date}. Please contact the school if this record needs clarification.",
    },
    "elimu.exam.results": {
        "module": "elimu", "title": "Assessment results available",
        "body": "{student_name}'s {assessment_name} results for {term} are available. Summary: {results_summary}. Please sign in to the school portal for the full report. {school_name}",
    },
    "elimu.staff.payroll_due": {
        "module": "elimu", "title": "Payroll processing reminder",
        "body": "Payroll for {payroll_period} is due for processing on {payroll_date}. Please review the approved staff payroll register in {school_name}.",
    },

    "biashara.stock.low": {
        "module": "biashara", "title": "Low stock alert",
        "body": "{product_name} is running low at {business_name}: {stock_quantity} {unit} remain (reorder level: {reorder_level}). Review the stock dashboard.",
    },
    "biashara.debt.due": {
        "module": "biashara", "title": "Customer balance due",
        "body": "Hello {customer_name}, your outstanding balance of KES {amount} for {business_name} is due on {due_date}. Please contact us if you need a statement.",
    },
    "biashara.sales.daily_summary": {
        "module": "biashara", "title": "Daily sales summary",
        "body": "{business_name} daily summary for {report_date}: {sales_count} sales totalling KES {sales_total}. Recorded expenses: KES {expenses_total}. Net before other costs: KES {net_total}.",
    },
    "biashara.supplier.reorder": {
        "module": "biashara", "title": "Supplier reorder draft",
        "body": "Reorder draft for {supplier_name}: {product_name}, {reorder_quantity} {unit}. Requested delivery date: {delivery_date}. Review quantities before sending.",
    },
    "biashara.staff.shift_reminder": {
        "module": "biashara", "title": "Staff shift reminder",
        "body": "Hello {staff_name}, your shift at {business_name} is scheduled for {shift_date}, {shift_time}. Please check in using the normal attendance process.",
    },

    "shamba.crop.planting_guide": {
        "module": "shamba", "title": "Planting guide",
        "body": "Planting plan for {crop_name}: target date {planting_date}, plot {plot_name}, soil pH {soil_ph}. Follow the crop spacing and seed-rate guidance saved for this farm.",
    },
    "shamba.crop.watering_due": {
        "module": "shamba", "title": "Watering reminder",
        "body": "{crop_name} on {farm_name} is due for watering {watering_time}. Adjust the amount to the crop stage and current soil moisture.",
    },
    "shamba.crop.harvest_due": {
        "module": "shamba", "title": "Harvest window reminder",
        "body": "{crop_name} on {farm_name} is approaching its harvest window ({harvest_date}). Check maturity and market readiness before harvesting.",
    },
    "shamba.crop.pest_alert": {
        "module": "shamba", "title": "Crop health alert",
        "body": "A {severity} crop-health risk was detected for {crop_name}: {pest_name}. Inspect the affected plants and follow the verified treatment guidance before applying chemicals.",
    },
    "shamba.harvest.ready_for_school_market": {
        "module": "shamba", "title": "Harvest listing draft",
        "body": "{crop_name} is ready for the Jumuiya Schools marketplace: {quantity} {unit} available from {farm_name}. Review quality, price and availability before publishing.",
    },

    "community.post.suggestion": {
        "module": "community", "title": "Suggested community update",
        "body": "Suggested update for {group_name}: {suggested_summary}. Review this draft before sharing with the group.",
    },
    "community.chat.summary": {
        "module": "community", "title": "Group conversation summary",
        "body": "Summary for {group_name}: {chat_summary}. Open the group to review the original conversation and any decisions.",
    },
    "faith.sda.lesson_reminder": {
        "module": "faith", "title": "SDA lesson reminder",
        "body": "Your Sabbath School lesson for {lesson_week} is ready. Today's focus: {lesson_title}. Open RevelaCode Faith to continue your study.",
    },
    "faith.prophetic.study_summary": {
        "module": "faith", "title": "Prophetic study summary",
        "body": "Study summary for {study_title}: {study_summary}. Review the cited Bible passages and source notes in RevelaCode Faith.",
    },
}

EVENT_ALIASES = {
    "schools": "elimu",
    "school": "elimu",
    "jumuiya_schools": "elimu",
    "jumuiya_biashara": "biashara",
    "jumuiya_shamba": "shamba",
    "jumuiya_communities": "community",
    "communities": "community",
    "revela_faith": "faith",
}


class _SafeContext(dict):
    def __missing__(self, key: str) -> str:
        fallbacks = {
            "parent_name": "Parent/Guardian",
            "student_name": "your child",
            "school_name": "the school",
            "business_name": "your business",
            "customer_name": "Customer",
            "staff_name": "Team member",
            "farm_name": "your farm",
            "group_name": "your group",
        }
        return fallbacks.get(key, "—")


def _clean(value: Any, limit: int = 240) -> str:
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _context_values(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError("context must be a JSON object.")
    if len(value) > 40:
        raise ValueError("context contains too many fields.")
    result: dict[str, str] = {}
    for key, item in value.items():
        name = _clean(key, 64)
        if not name or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", name):
            continue
        if isinstance(item, (dict, list, tuple)):
            item = ", ".join(_clean(part, 80) for part in item[:10]) if isinstance(item, (list, tuple)) else ""
        result[name] = _clean(item, 240)
    return result


def render_message(module: str, event: str, context: Mapping[str, Any] | None = None) -> dict[str, str]:
    """Pure renderer used by the API and unit tests."""
    normalized_module = EVENT_ALIASES.get(_clean(module, 40).lower(), _clean(module, 40).lower())
    event_key = _clean(event, 100).lower()
    if event_key not in TEMPLATES:
        event_key = normalized_module + "." + event_key
    template = TEMPLATES.get(event_key)
    if template is None or template["module"] != normalized_module:
        raise ValueError("Unsupported RevelaAI automation event.")
    values = _context_values(context or {})
    title = _clean(template["title"].format_map(_SafeContext(values)), 160)
    message = _clean(template["body"].format_map(_SafeContext(values)), 1900)
    return {"module": normalized_module, "event": event_key, "title": title, "message": message}


def list_templates(module: str | None = None) -> list[dict[str, str]]:
    normalized = EVENT_ALIASES.get(_clean(module, 40).lower(), _clean(module, 40).lower()) if module else None
    return [
        {"event": event, "module": item["module"], "title": item["title"]}
        for event, item in TEMPLATES.items()
        if normalized is None or item["module"] == normalized
    ]


def get_preferences(user_id: str, module: str) -> dict[str, Any]:
    row = collection(PREFERENCES).find_one({"user_id": str(user_id), "module": module})
    return {
        "module": module,
        "auto_send_enabled": bool(row and row.get("auto_send_enabled") is True),
        "channels": list(row.get("channels") or ["in_app"]) if row else ["in_app"],
        "approval_required": not bool(row and row.get("auto_send_enabled") is True),
    }


def set_preferences(user_id: str, module: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ValueError("preferences must be a JSON object.")
    enabled = data.get("auto_send_enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("auto_send_enabled must be a boolean.")
    channels = data.get("channels", ["in_app"])
    if not isinstance(channels, list) or not channels or len(channels) > 3:
        raise ValueError("channels must be a non-empty list.")
    allowed = {"in_app", "sms", "whatsapp", "email"}
    normalized_channels = list(dict.fromkeys(_clean(x, 20).lower() for x in channels))
    if any(channel not in allowed for channel in normalized_channels):
        raise ValueError("Unsupported delivery channel.")
    now = datetime.now(timezone.utc)
    collection(PREFERENCES).update_one(
        {"user_id": str(user_id), "module": module},
        {"$set": {
            "user_id": str(user_id), "module": module,
            "auto_send_enabled": enabled, "channels": normalized_channels,
            "updated_at": now,
        }, "$setOnInsert": {"created_at": now}},
        upsert=True,
    )
    return get_preferences(user_id, module)


def automate(module: str, event: str, *, user_id: str, context: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Generate and persist a ready-to-review message from a domain event."""
    if not user_id:
        raise ValueError("Authenticated user is required.")
    rendered = render_message(module, event, context)
    preferences = get_preferences(user_id, rendered["module"])

    # This is a prepared message, not proof of SMS/WhatsApp/email delivery.
    # An external provider dispatcher must claim the outbox item before it
    # can move to delivered; the default state is always reviewable.
    message_id = uuid.uuid4().hex
    # No provider worker is installed on this branch. Never report a message
    # as queued or sent merely because the user enabled automatic delivery.
    status = "approval_required" if not preferences["auto_send_enabled"] else "dispatch_not_configured"

    created_at = datetime.now(timezone.utc)
    item = {
        "message_id": message_id,
        "user_id": str(user_id),
        **rendered,
        "context_keys": sorted(_context_values(context or {}).keys()),
        "recipient": _clean((context or {}).get("recipient") or (context or {}).get("recipient_id") or "", 180),
        "recipients": [
            _clean(value, 180)
            for value in ((context or {}).get("recipients") or [])
            if _clean(value, 180)
        ][:100] if isinstance((context or {}).get("recipients"), list) else [],
        "channels": preferences["channels"],
        "auto_send_enabled": preferences["auto_send_enabled"],
        "approval_required": not preferences["auto_send_enabled"],
        "status": status,
        "created_at": created_at,
        "updated_at": created_at,
    }
    collection(OUTBOX).insert_one(item)
    return {
        "message_id": message_id,
        "module": rendered["module"],
        "event": rendered["event"],
        "title": rendered["title"],
        "message": rendered["message"],
        "channels": preferences["channels"],
        "auto_send_enabled": preferences["auto_send_enabled"],
        "approval_required": not preferences["auto_send_enabled"],
        "dispatch_status": status,
        "action": {
            "type": "send_message",
            "message_id": message_id,
            "requires_approval": not preferences["auto_send_enabled"],
        },
    }
