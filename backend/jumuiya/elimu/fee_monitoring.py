"""Deterministic, approval-first Elimu overdue-fee monitoring.

This module creates Bursar review drafts only. It never sends email, SMS,
WhatsApp, or payment prompts.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.database import collection

logger = logging.getLogger("revelacode.elimu.fee_monitoring")

SCHOOLS = "jumuiya_schools"
STUDENTS = "jumuiya_students"
FEES = "jumuiya_fees"
REMINDERS = "jumuiya_elimu_fee_reminders"
MONITOR_STATE = "jumuiya_elimu_fee_monitor_state"
MAX_SCHOOLS_PER_CYCLE = 25
MAX_STUDENTS_PER_SCHOOL = 1000
MAX_FEE_ROWS_PER_SCHOOL = 5000
KENYA_TZ = ZoneInfo("Africa/Nairobi")


def _text(value, limit=200):
    return str(value or "").strip()[:limit]


def _money(value):
    try:
        number = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(0.0, number) if number == number and number not in (float("inf"), float("-inf")) else 0.0


def _due_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = _text(value, 40)
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _manual_whatsapp_url(student, school, status, overdue_items):
    from urllib.parse import quote
    from backend.jumuiya.elimu.finance_routes import _normalize_whatsapp_phone

    phone = _normalize_whatsapp_phone(student.get("guardian_phone"))
    if not phone:
        return "", "guardian_phone_missing_or_invalid"
    school_name = _text(school.get("name") or school.get("school_name"), 160) or "the school"
    student_name = _text(student.get("full_name") or student.get("name"), 160) or "the learner"
    admission = _text(student.get("admission_number"), 120) or _text(student.get("_id"), 120)
    message = (
        f"School fee reminder from {school_name}\n"
        f"Student: {student_name} ({admission})\n"
        f"Outstanding balance: KES {float(status.get('balance') or 0):,.2f}\n"
        f"Overdue fee items: {len(overdue_items)}\n"
        "If you have already paid, please share your payment reference with the school Bursar. Thank you."
    )
    return f"https://wa.me/{phone.lstrip('+')}?text={quote(message)}", "approval_required"


def run_fee_monitoring_cycle(today=None):
    """Create at most one approval draft per overdue student per Kenya date."""
    from backend.jumuiya.elimu.finance_routes import _student_fee_status

    local_today = today or datetime.now(KENYA_TZ).date()
    if isinstance(local_today, datetime):
        local_today = local_today.date()
    if not isinstance(local_today, date):
        raise ValueError("today must be a date or datetime.")

    school_collection = collection(SCHOOLS)
    total_schools = school_collection.count_documents({})
    state_collection = collection(MONITOR_STATE)
    state = state_collection.find_one({"_id": "daily_fee_monitor"}) or {}
    offset = max(0, int(state.get("offset") or 0))
    if total_schools and offset >= total_schools:
        offset = 0
    schools = list(
        school_collection.find({}).sort("_id", 1).skip(offset).limit(MAX_SCHOOLS_PER_CYCLE)
    )
    if total_schools:
        next_offset = 0 if offset + len(schools) >= total_schools else offset + len(schools)
        state_collection.update_one(
            {"_id": "daily_fee_monitor"},
            {"$set": {"offset": next_offset, "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
    examined = 0
    drafts_created = 0
    skipped = 0

    for school in schools:
        school_id = _text(school.get("school_id") or school.get("_id"), 160)
        if not school_id:
            skipped += 1
            continue
        students = list(
            collection(STUDENTS).find({"school_id": school_id}).limit(MAX_STUDENTS_PER_SCHOOL)
        )
        fee_rows = list(
            collection(FEES).find({"school_id": school_id}).limit(MAX_FEE_ROWS_PER_SCHOOL)
        )
        for student in students:
            examined += 1
            status = _student_fee_status(student, fee_rows)
            if not status.get("fee_records") or float(status.get("balance") or 0) <= 0:
                continue

            overdue_items = []
            for fee in fee_rows:
                fee_student_id = _text(fee.get("student_id"), 160)
                fee_admission = _text(fee.get("admission_number"), 120)
                student_id = _text(student.get("_id") or student.get("id"), 160)
                admission = _text(student.get("admission_number"), 120)
                belongs = (
                    fee_student_id == student_id
                    or (admission and fee_student_id == admission)
                    or (not fee_student_id and admission and fee_admission == admission)
                )
                if not belongs:
                    continue
                amount = _money(fee.get("amount"))
                paid_raw = fee.get("amount_paid")
                if paid_raw is None:
                    paid_raw = fee.get("paid_amount")
                paid = min(amount, _money(paid_raw))
                if amount - paid <= 0:
                    continue
                due = _due_date(fee.get("due_date"))
                if due and due < local_today:
                    overdue_items.append({
                        "fee_id": _text(fee.get("_id") or fee.get("id"), 160),
                        "due_date": due.isoformat(),
                        "balance": round(amount - paid, 2),
                    })

            if not overdue_items:
                continue

            student_id = _text(student.get("_id") or student.get("id"), 160)
            if not student_id:
                skipped += 1
                continue
            reminder_key = f"{school_id}:{student_id}:{local_today.isoformat()}"
            reminder_id = hashlib.sha256(reminder_key.encode("utf-8")).hexdigest()
            manual_url, whatsapp_status = _manual_whatsapp_url(
                student, school, status, overdue_items
            )
            record = {
                "_id": reminder_id,
                "school_id": school_id,
                "student_id": status.get("student_id"),
                "admission_number": status.get("admission_number"),
                "student_name": status.get("student_name"),
                "source": "daily_fee_monitor",
                "monitoring_key": reminder_key,
                "status": "awaiting_approval",
                "approval_required": True,
                "channels_sent": [],
                "channels_attempted": [],
                "whatsapp_delivery_status": whatsapp_status,
                "manual_whatsapp_available": bool(manual_url),
                "manual_whatsapp_url": manual_url,
                "overdue_fee_items": overdue_items,
                "amount_required": status.get("amount_required", 0),
                "amount_paid": status.get("amount_paid", 0),
                "balance": status.get("balance", 0),
                "warnings": [] if manual_url else ["Parent/guardian WhatsApp number is missing or invalid; Registrar review is required."],
                "created_at": datetime.now(timezone.utc),
                "created_by": "elimu_fee_monitor",
            }
            try:
                collection(REMINDERS).insert_one(record)
                drafts_created += 1
            except DuplicateKeyError:
                pass

    result = {
        "date": local_today.isoformat(),
        "schools_examined": len(schools),
        "students_examined": examined,
        "drafts_created": drafts_created,
        "skipped": skipped,
        "delivery_performed": False,
    }
    logger.info("Elimu fee monitoring completed: %s", result)
    return result
