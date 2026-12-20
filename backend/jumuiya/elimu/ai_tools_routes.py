"""Permission-scoped read tools exposed to RevelaAI for Elimu.

These endpoints are read-only and return a deliberately small student summary.
Every request resolves the caller's active school membership server-side.
"""
from __future__ import annotations

import re

from flask import Blueprint, request

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.core.permissions import current_user_id, require_authenticated
from backend.jumuiya.core.responses import ok
from backend.jumuiya.elimu.permissions import authorize

ai_tools_bp = Blueprint("jumuiya_elimu_ai_tools", __name__)

STUDENTS = "jumuiya_students"
MAX_PAGE_SIZE = 25
MAX_SEARCH_LENGTH = 100


def _positive_int(value: str | None, default: int, maximum: int | None = None) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    parsed = max(1, parsed)
    return min(parsed, maximum) if maximum else parsed


def _student_query(member: dict, *, search: str = "", class_id: str = "") -> dict:
    """Build a tenant-bound query; teachers are additionally class-bound."""
    school_id = str(member.get("school_id") or "").strip()
    if not school_id:
        return {"_id": {"$exists": False}}

    query: dict = {"school_id": school_id}
    role = str(member.get("role") or "").strip().lower()
    responsibilities = set(member.get("responsibilities") or [])
    schoolwide_academic_duty = bool(responsibilities & {
        "registrar", "director_of_studies", "deputy_principal", "deputy_head_teacher", "exam_coordinator"
    })
    assigned = [
        str(value).strip()
        for value in member.get("assigned_class_ids", [])
        if str(value).strip()
    ]

    if class_id:
        query["class_id"] = class_id
    elif role == "teacher" and not schoolwide_academic_duty:
        # An empty assignment list must never widen teacher access.
        query["class_id"] = {"$in": assigned} if assigned else {"$in": ["__no_assigned_classes__"]}

    term = str(search or "").strip()[:MAX_SEARCH_LENGTH]
    if term:
        pattern = re.escape(term)
        query["$or"] = [
            {"full_name": {"$regex": pattern, "$options": "i"}},
            {"admission_number": {"$regex": pattern, "$options": "i"}},
            {"student_code": {"$regex": pattern, "$options": "i"}},
        ]
    return query


def _student_summary(document: dict) -> dict:
    """Return only fields needed for ordinary school-operational assistance."""
    return {
        "id": str(document.get("_id", "")),
        "admission_number": str(document.get("admission_number") or ""),
        "student_code": str(document.get("student_code") or ""),
        "full_name": str(document.get("full_name") or ""),
        "class_id": str(document.get("class_id") or ""),
        "class_name": str(document.get("class_name") or ""),
        "stream": str(document.get("stream") or ""),
        "status": str(document.get("status") or ""),
        "enrollment_date": document.get("enrollment_date"),
        "leaving_date": document.get("leaving_date"),
    }


@ai_tools_bp.get("/tools/students")
@require_authenticated
def ai_search_students():
    """Search/list student summaries within the caller's authorized school."""
    uid = str(current_user_id())
    # A user with memberships in multiple schools must select the active school.
    # The supplied ID is only a selector: authorize() verifies membership in it.
    school_id = str(request.args.get("school_id") or "").strip()
    if not school_id:
        raise APIError(
            "Select an active school before asking RevelaAI to read student records.",
            409,
            "active_school_required",
        )

    requested_class = str(request.args.get("class_id") or "").strip()
    member = authorize(
        uid,
        "students.view",
        school_id,
        class_id=requested_class or None,
    )

    page = _positive_int(request.args.get("page"), 1)
    page_size = _positive_int(request.args.get("page_size"), 10, MAX_PAGE_SIZE)
    search = str(request.args.get("q") or "").strip()[:MAX_SEARCH_LENGTH]
    query = _student_query(
        member,
        search=search,
        class_id=requested_class,
    )

    students = collection(STUDENTS)
    total = students.count_documents(query)
    offset = (page - 1) * page_size
    cursor = (
        students.find(query)
        .sort([("class_name", 1), ("full_name", 1)])
        .skip(offset)
        .limit(page_size)
    )

    return ok({
        "items": [_student_summary(item) for item in cursor],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        },
        "scope": {
            "school_id": str(member.get("school_id") or ""),
            "role": str(member.get("role") or ""),
            "permission": "students.view",
        },
        "read_only": True,
    })
