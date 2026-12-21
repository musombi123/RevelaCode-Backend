from backend.jumuiya.elimu.schemas import academic_setup_payload


def test_academic_setup_payload_requires_levels_streams_and_courses():
    payload = academic_setup_payload({
        "levels": ["Grade 6", "Grade 7"],
        "streams_by_level": {
            "Grade 6": ["North", "South"],
            "Grade 7": ["East"],
        },
        "courses_by_level": {
            "Grade 6": ["English", "Mathematics"],
            "Grade 7": ["English", "Science"],
        },
        "academic_year": "2027",
    })

    assert payload["levels"] == ["Grade 6", "Grade 7"]
    assert payload["streams_by_level"]["Grade 6"] == ["North", "South"]
    assert payload["courses_by_level"]["Grade 7"] == ["English", "Science"]
    assert payload["academic_year"] == "2027"


def test_academic_setup_payload_deduplicates_names_case_insensitively():
    payload = academic_setup_payload({
        "levels": ["Grade 6", "Grade 6"],
        "streams_by_level": {"Grade 6": ["North", "north", "South"]},
        "courses_by_level": {"Grade 6": ["English", "english", "Maths"]},
    })

    assert payload["levels"] == ["Grade 6"]
    assert payload["streams_by_level"]["Grade 6"] == ["North", "South"]
    assert payload["courses_by_level"]["Grade 6"] == ["English", "Maths"]


def test_academic_setup_payload_rejects_level_without_streams():
    try:
        academic_setup_payload({
            "levels": ["Grade 6"],
            "streams_by_level": {"Grade 6": []},
            "courses_by_level": {"Grade 6": ["English"]},
        })
    except ValueError as exc:
        assert "stream" in str(exc).lower()
    else:
        raise AssertionError("Expected a validation error for missing streams")


def test_academic_setup_payload_rejects_level_without_courses():
    try:
        academic_setup_payload({
            "levels": ["Grade 6"],
            "streams_by_level": {"Grade 6": ["North"]},
            "courses_by_level": {"Grade 6": []},
        })
    except ValueError as exc:
        assert "course" in str(exc).lower()
    else:
        raise AssertionError("Expected a validation error for missing courses")
