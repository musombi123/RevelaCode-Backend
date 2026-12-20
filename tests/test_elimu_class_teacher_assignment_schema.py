from backend.jumuiya.elimu.staff.schemas import assignment_payload


def test_assignment_payload_supports_class_teacher_flag():
    payload = assignment_payload({
        "teacher_user_id": "teacher-1",
        "class_id": "grade-7-blue",
        "subjects": ["Mathematics"],
        "is_class_teacher": True,
    })

    assert payload["is_class_teacher"] is True
    assert payload["subjects"] == ["Mathematics"]


def test_assignment_payload_defaults_class_teacher_to_false():
    payload = assignment_payload({
        "teacher_user_id": "teacher-1",
        "class_id": "grade-7-blue",
    })

    assert payload["is_class_teacher"] is False


def test_assignment_payload_rejects_invalid_class_teacher_flag():
    import pytest

    with pytest.raises(ValueError):
        assignment_payload({
            "teacher_user_id": "teacher-1",
            "class_id": "grade-7-blue",
            "is_class_teacher": "sometimes",
        })
