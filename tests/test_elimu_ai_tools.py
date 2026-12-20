from __future__ import annotations

from backend.jumuiya.elimu.ai_tools_routes import _student_query, _student_summary


def test_student_query_is_always_school_scoped():
    query = _student_query(
        {"school_id": "school-a", "role": "registrar"},
        search="Ann",
    )
    assert query["school_id"] == "school-a"
    assert "$or" in query


def test_teacher_query_is_limited_to_assigned_classes():
    query = _student_query(
        {
            "school_id": "school-a",
            "role": "teacher",
            "assigned_class_ids": ["class-1", "class-2"],
        }
    )
    assert query["school_id"] == "school-a"
    assert query["class_id"] == {"$in": ["class-1", "class-2"]}


def test_teacher_with_no_assignments_cannot_list_students():
    query = _student_query(
        {"school_id": "school-a", "role": "teacher", "assigned_class_ids": []}
    )
    assert query["school_id"] == "school-a"
    assert query["class_id"]["$in"]


def test_class_filter_is_explicit_and_search_is_escaped():
    query = _student_query(
        {"school_id": "school-a", "role": "registrar"},
        search="A.*",
        class_id="class-3",
    )
    assert query["class_id"] == "class-3"
    assert query["$or"][0]["full_name"]["$regex"] == r"A\.\*"


def test_student_summary_excludes_guardian_and_date_of_birth_fields():
    summary = _student_summary({
        "_id": "student-1",
        "admission_number": "A001",
        "full_name": "Sample Student",
        "guardian_phone": "+254700000000",
        "guardian_email": "guardian@example.test",
        "date_of_birth": "2012-01-01",
        "address": "Private address",
    })
    assert summary["id"] == "student-1"
    assert summary["full_name"] == "Sample Student"
    assert "guardian_phone" not in summary
    assert "guardian_email" not in summary
    assert "date_of_birth" not in summary
    assert "address" not in summary

def test_ai_student_read_requires_explicit_active_school():
    import pytest
    from flask import Flask, g
    from backend.jumuiya.core.errors import APIError
    from backend.jumuiya.elimu.ai_tools_routes import ai_search_students

    app = Flask(__name__)
    with app.test_request_context("/tools/students"):
        g.jumuiya_user = {"id": "user-1"}
        with pytest.raises(APIError) as exc:
            ai_search_students()
    assert exc.value.code == "active_school_required"
