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


def test_internal_elimu_bridge_authorizes_school_and_returns_bounded_summary(monkeypatch):
    from flask import Flask
    from backend.ai_gateway import elimu as bridge

    captured = {}
    monkeypatch.setattr(
        bridge,
        "authorize",
        lambda user_id, permission, school_id, **kwargs: (
            captured.update(user_id=user_id, permission=permission, school_id=school_id)
            or {"school_id": school_id, "role": "registrar"}
        ),
    )

    class Cursor:
        def sort(self, *_args):
            return self
        def skip(self, _offset):
            return self
        def limit(self, _limit):
            return self
        def __iter__(self):
            return iter([{
                "_id": "student-1",
                "full_name": "Amina Student",
                "admission_number": "ADM-001",
                "guardian_phone": "+254700000000",
            }])

    class Students:
        def count_documents(self, query):
            assert query["school_id"] == "school-1"
            return 1
        def find(self, query):
            assert query["school_id"] == "school-1"
            return Cursor()

    monkeypatch.setattr(bridge, "collection", lambda _name: Students())
    app = Flask(__name__)
    with app.test_request_context("/api/ai/elimu/intelligence"):
        result = bridge.run_elimu_operation(
            user_id="user-1",
            operation="search_students",
            payload={"school_id": "school-1", "q": "Amina", "page_size": 500},
        )

    assert captured == {
        "user_id": "user-1",
        "permission": "students.view",
        "school_id": "school-1",
    }
    assert result["pagination"]["page_size"] == 25
    assert result["items"][0]["full_name"] == "Amina Student"
    assert "guardian_phone" not in result["items"][0]


def test_internal_elimu_bridge_rejects_missing_school_before_authorization(monkeypatch):
    import pytest
    from flask import Flask
    from backend.ai_gateway import elimu as bridge
    from backend.jumuiya.core.errors import APIError

    monkeypatch.setattr(
        bridge,
        "authorize",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Must not authorize without school")),
    )
    app = Flask(__name__)
    with app.test_request_context("/api/ai/elimu/intelligence"):
        with pytest.raises(APIError) as exc:
            bridge.run_elimu_operation(
                user_id="user-1",
                operation="search_students",
                payload={},
            )
    assert exc.value.code == "active_school_required"


def test_ai_context_lists_verified_school_choices_without_picking_one(monkeypatch):
    from backend.jumuiya.elimu import ai_context_routes as context_routes

    memberships = [
        {"school_id": "school-b", "user_id": "user-1", "role": "teacher", "status": "active"},
        {"school_id": "school-a", "user_id": "user-1", "role": "registrar", "status": "active"},
    ]
    monkeypatch.setattr(
        context_routes,
        "collection",
        lambda name: type("Collection", (), {
            "find": lambda self, _query: memberships if name == context_routes.MEMBERS else []
        })(),
    )
    monkeypatch.setattr(
        context_routes.staff_services,
        "_school_document",
        lambda school_id: {"name": {"school-a": "Alpha School", "school-b": "Beta School"}[school_id], "status": "active"},
    )

    options = context_routes._authorized_school_options("user-1")
    assert [item["school_id"] for item in options] == ["school-a", "school-b"]
    assert [item["school_name"] for item in options] == ["Alpha School", "Beta School"]
    assert {item["role"] for item in options} == {"registrar", "teacher"}
