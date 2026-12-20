from backend.jumuiya.elimu.sync.mapper import canonical_record


def test_student_import_defaults_missing_status_to_active():
    record = canonical_record(
        "students",
        {
            "admission_number": "JA-001",
            "full_name": "Test Learner",
        },
        school_id="school-123",
    )

    assert record["status"] == "active"
    assert record["school_id"] == "school-123"


def test_student_import_preserves_valid_explicit_status():
    for status in ("inactive", "graduated", "transferred", "suspended"):
        record = canonical_record(
            "student",
            {
                "admission_number": "JA-002",
                "full_name": "Test Learner",
                "status": status,
            },
            school_id="school-123",
        )

        assert record["status"] == status


def test_student_import_normalizes_status_and_defaults_invalid_values():
    normalized = canonical_record(
        "student",
        {
            "admission_number": "JA-003",
            "full_name": "Test Learner",
            "status": "  INACTIVE ",
        },
    )
    invalid = canonical_record(
        "student",
        {
            "admission_number": "JA-004",
            "full_name": "Test Learner",
            "status": "enrolled-but-unknown",
        },
    )

    assert normalized["status"] == "inactive"
    assert invalid["status"] == "active"
