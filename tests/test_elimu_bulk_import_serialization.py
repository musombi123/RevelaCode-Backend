from datetime import date

from backend.jumuiya.elimu.sync.bulk_import import _bson_safe_value


def test_bson_safe_value_converts_nested_sets_deterministically():
    value = {
        "allowed_fields": {"student_id", "admission_number", "class_name"},
        "nested": [{"fields": {"English", "Mathematics"}}],
    }

    normalized = _bson_safe_value(value)

    assert normalized["allowed_fields"] == [
        "admission_number",
        "class_name",
        "student_id",
    ]
    assert normalized["nested"][0]["fields"] == ["English", "Mathematics"]


def test_bson_safe_value_preserves_existing_supported_values():
    value = {"date": date(2026, 12, 20), "marks": [70, 85]}

    normalized = _bson_safe_value(value)

    assert normalized == {"date": "2026-12-20", "marks": [70, 85]}
