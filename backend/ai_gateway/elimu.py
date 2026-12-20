"""Internal service-key bridge for permission-scoped Elimu AI operations."""
from __future__ import annotations

from typing import Any

from flask import g

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.elimu.ai_tools_routes import (
    MAX_PAGE_SIZE,
    MAX_SEARCH_LENGTH,
    STUDENTS,
    _positive_int,
    _student_query,
    _student_summary,
)
from backend.jumuiya.elimu.permissions import authorize


def run_elimu_operation(*, user_id: str, operation: str, payload: dict[str, Any] | None = None) -> dict:
    """Run one allowlisted, read-only Elimu operation for a verified user."""
    uid = str(user_id or "").strip()
    if not uid:
        raise APIError("Authenticated user ID is required.", 401, "missing_user_id")

    data = payload if isinstance(payload, dict) else {}
    action = str(operation or "").strip().lower()
    if action != "search_students":
        raise APIError("Unsupported Elimu AI operation.", 422, "unsupported_operation")

    school_id = str(data.get("school_id") or "").strip()
    if not school_id:
        raise APIError("Select an active school before reading student records.", 409, "active_school_required")

    # The service-key gateway has already authenticated RevelaAI and validated
    # this user ID against its signed-in session. Populate the same request-local
    # identity expected by the shared Elimu authorization policy.
    g.jumuiya_user = {"id": uid}
    requested_class = str(data.get("class_id") or "").strip()
    member = authorize(
        uid,
        "students.view",
        school_id,
        class_id=requested_class or None,
    )

    page = _positive_int(str(data.get("page") or "1"), 1)
    page_size = _positive_int(str(data.get("page_size") or "10"), 10, MAX_PAGE_SIZE)
    search = str(data.get("q") or "").strip()[:MAX_SEARCH_LENGTH]
    query = _student_query(member, search=search, class_id=requested_class)

    students = collection(STUDENTS)
    total = students.count_documents(query)
    offset = (page - 1) * page_size
    cursor = (
        students.find(query)
        .sort([("class_name", 1), ("full_name", 1)])
        .skip(offset)
        .limit(page_size)
    )
    return {
        "operation": action,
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
    }


__all__ = ["run_elimu_operation"]
