"""Read-only, authenticated context endpoint for a signed-in Elimu member.

Only the caller's own membership, teacher assignments and timetable are
returned. Student-level records, gradebooks, guardian contacts and HR secrets
are deliberately excluded from this automatic context contract.
"""
from __future__ import annotations

from flask import Blueprint

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.jumuiya.core.responses import ok
from backend.jumuiya.elimu.permissions import authorize
from backend.jumuiya.elimu.staff import services as staff_services
from backend.jumuiya.elimu.timetable import services as timetable_services

ai_context_bp = Blueprint("jumuiya_elimu_ai_context", __name__)


def _pick(source: dict, keys: tuple[str, ...]) -> dict:
    if not isinstance(source, dict):
        return {}
    return {
        key: source[key]
        for key in keys
        if key in source and source[key] is not None
    }


@ai_context_bp.get("/ai-context")
@require_authenticated
def current_user_ai_context():
    """Return verified, caller-scoped Elimu context for RevelaAI."""
    uid = str(current_user_id())

    try:
        # This permission check resolves an active tenant membership and
        # returns its authoritative role and class-scope metadata.
        member = authorize(uid, "teacher_assignments.view")
    except APIError as exc:
        if exc.code in {
            "elimu_membership_required",
            "elimu_membership_inactive",
            "permission_denied",
        }:
            return ok({
                "available": False,
                "domain": "elimu",
                "reason": "no_authorized_elimu_membership",
            })
        raise

    school_id = str(member.get("school_id") or "")
    if not school_id:
        return ok({
            "available": False,
            "domain": "elimu",
            "reason": "school_membership_missing",
        })

    role = str(member.get("role") or "").strip().lower()
    school_doc = staff_services._school_document(school_id)
    institution = _pick(school_doc or {}, (
        "name", "school_name", "institution_name", "county", "sub_county",
        "country", "curriculum", "academic_year", "current_term", "timezone",
    ))
    institution["school_id"] = school_id

    safe_member = _pick(member, (
        "user_id", "role", "status", "department", "subjects",
        "assigned_class_ids", "learning_area_ids", "teaching_profile",
    ))

    assignments: list[dict] = []
    timetable: list[dict] = []
    if role == "teacher":
        assignment_result = staff_services.list_assignments(uid, uid)
        try:
            timetable_result = timetable_services.view_for_teacher(uid)
        except APIError as exc:
            if exc.code != "permission_denied":
                raise
        raw_assignments = assignment_result.get("assignments", []) if isinstance(assignment_result, dict) else []
        raw_timetable = timetable_result.get("entries", []) if isinstance(timetable_result, dict) else []

        assignments = [
            _pick(item, (
                "class_id", "class_name", "teacher_user_id", "subjects",
                "learning_area_ids", "status",
            ))
            for item in raw_assignments[:40]
            if isinstance(item, dict)
        ]
        timetable = [
            _pick(item, (
                "day", "period_id", "start_time", "end_time", "subject",
                "class_id", "class_name", "room", "status", "lesson_id",
            ))
            for item in raw_timetable[:60]
            if isinstance(item, dict)
        ]

    return ok({
        "available": True,
        "domain": "elimu",
        "source": "revelacode_jumuiya_authoritative",
        "user_id": uid,
        "role": role,
        "institution": institution,
        "membership": safe_member,
        "teaching_assignments": assignments,
        "timetable": timetable,
        "scope": "authenticated_user_membership_and_own_teacher_assignments_and_timetable",
    })
