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
