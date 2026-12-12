"""Read-only, authenticated context endpoint for the signed-in Elimu staff member.

The endpoint deliberately returns only the caller's own staff record, teaching
assignments and timetable. Student-level records and gradebooks are excluded.
"""
from __future__ import annotations

from flask import Blueprint

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.jumuiya.core.responses import ok
from backend.jumuiya.elimu.staff import services as staff_services
from backend.jumuiya.elimu.timetable import services as timetable_services

ai_context_bp = Blueprint("jumuiya_elimu_ai_context", __name__)


def _pick(source: dict, keys: tuple[str, ...]) -> dict:
    if not isinstance(source, dict):
        return {}
    return {key: source[key] for key in keys if key in source and source[key] is not None}


@ai_context_bp.get("/ai-context")
@require_authenticated
def current_user_ai_context():
    """Return verified, caller-scoped teacher context for RevelaAI."""
    uid = str(current_user_id())
    try:
        staff = staff_services.get_staff(uid, uid)
        assignment_result = staff_services.list_assignments(uid, uid)
        timetable_result = timetable_services.view_for_teacher(uid)
    except APIError as exc:
        # A normal non-school account must still be able to use RevelaAI.
        if exc.code in {
            "staff_not_found",
            "school_membership_required",
            "school_required",
            "staff_membership_required",
        }:
            return ok({
                "available": False,
                "domain": "elimu",
                "reason": "no_active_elimu_staff_membership",
            })
        raise

    if not isinstance(staff, dict):
        return ok({
            "available": False,
            "domain": "elimu",
            "reason": "staff_profile_unavailable",
        })

    assignments = assignment_result.get("assignments", []) if isinstance(assignment_result, dict) else []
    timetable = timetable_result.get("entries", []) if isinstance(timetable_result, dict) else []

    safe_staff = _pick(staff, (
        "user_id", "school_id", "role", "status", "department",
        "subjects", "assigned_class_ids", "learning_area_ids",
        "teaching_profile", "employment", "identity",
    ))
    # Do not pass contact details, invitation metadata, or private HR fields.
    identity = safe_staff.get("identity")
    if isinstance(identity, dict):
        safe_staff["identity"] = _pick(identity, ("display_name", "preferred_name"))

    safe_assignments = [
        _pick(item, (
            "class_id", "class_name", "teacher_user_id", "subjects",
            "learning_area_ids", "status",
        ))
        for item in assignments[:40]
        if isinstance(item, dict)
    ]
    safe_timetable = [
        _pick(item, (
            "day", "period_id", "start_time", "end_time", "subject",
            "class_id", "class_name", "room", "status", "lesson_id",
        ))
        for item in timetable[:60]
        if isinstance(item, dict)
    ]

    school_id = str(staff.get("school_id") or "")
    school_doc = staff_services._school_document(school_id) if school_id else {}
    institution = _pick(school_doc or {}, (
        "name", "school_name", "institution_name", "county", "sub_county",
        "country", "curriculum", "academic_year", "current_term", "timezone",
    ))
    institution["school_id"] = school_id

    return ok({
        "available": True,
        "domain": "elimu",
        "source": "revelacode_jumuiya_authoritative",
        "user_id": uid,
        "institution": institution,
        "staff": safe_staff,
        "teaching_assignments": safe_assignments,
        "timetable": safe_timetable,
        "scope": "authenticated_user_own_staff_profile_assignments_and_timetable",
    })
