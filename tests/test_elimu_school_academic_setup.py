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



def test_require_school_academic_setup_blocks_incomplete_school(monkeypatch):
    from backend.jumuiya.core.errors import APIError
    from backend.jumuiya.elimu import services

    monkeypatch.setattr(
        services,
        "school_setup_status",
        lambda _user_id: {"complete": False, "next_step": "academic_structure"},
    )

    try:
        services.require_school_academic_setup("user-1")
    except APIError as exc:
        assert exc.status_code == 409
        assert exc.code == "academic_structure_required"
        assert "Principal" in exc.message
    else:
        raise AssertionError("Expected incomplete school setup to block dependent writes")


def test_require_school_academic_setup_allows_complete_school(monkeypatch):
    from backend.jumuiya.elimu import services

    expected = {"complete": True, "next_step": "staff_and_learners"}
    monkeypatch.setattr(services, "school_setup_status", lambda _user_id: expected)

    assert services.require_school_academic_setup("user-1") is expected


def test_academic_setup_payload_generates_levels_for_comprehensive_school():
    payload = academic_setup_payload({
        "sections": ["ecd", "primary", "junior_secondary", "senior_secondary"],
        "pathways": ["stem", "arts_sports"],
        "streams_by_level": {
            **{level: ["East", "West"] for level in ["PP1", "PP2"]},
            **{f"Grade {grade}": ["A", "B"] for grade in range(1, 13)},
        },
        "courses_by_level": {
            **{level: ["Language Activities"] for level in ["PP1", "PP2"]},
            **{f"Grade {grade}": ["English"] for grade in range(1, 13)},
        },
        "academic_year": "2027",
    })

    assert payload["school_type"] == "comprehensive"
    assert payload["sections"] == ["ecd", "primary", "junior_secondary", "senior_secondary"]
    assert payload["levels"] == ["PP1", "PP2"] + [f"Grade {grade}" for grade in range(1, 13)]
    assert payload["pathways"] == ["stem", "arts_sports"]


def test_academic_setup_payload_rejects_unknown_school_section():
    try:
        academic_setup_payload({
            "sections": ["university"],
            "streams_by_level": {},
            "courses_by_level": {},
        })
    except ValueError as exc:
        assert "school sections" in str(exc).lower()
    else:
        raise AssertionError("Expected an invalid school section to be rejected")

def test_exact_class_match_requires_unambiguous_class_and_stream():
    from backend.jumuiya.elimu.services import _exact_class_match_for_student

    classes = [
        {"_id": "class-a", "name": "Grade 4", "stream": "East"},
        {"_id": "class-b", "name": "Grade 4", "stream": "West"},
    ]

    assert _exact_class_match_for_student(
        {"class_name": "Grade 4", "stream": "East"}, classes
    )["_id"] == "class-a"
    assert _exact_class_match_for_student(
        {"class_name": "Grade 4", "stream": ""}, classes
    ) is None


def test_exact_class_match_does_not_guess_missing_class_name():
    from backend.jumuiya.elimu.services import _exact_class_match_for_student

    assert _exact_class_match_for_student(
        {"class_name": "", "stream": "East"},
        [{"_id": "class-a", "name": "Grade 4", "stream": "East"}],
    ) is None

def test_academic_setup_payload_preserves_custom_levels_with_selected_sections():
    levels = ["Grade 1", "Grade 2", "Grade 3", "Grade 4", "Grade 5", "Grade 6", "Baby Class"]
    payload = academic_setup_payload({
        "sections": ["primary"],
        "levels": levels,
        "streams_by_level": {level: ["A"] for level in levels},
        "courses_by_level": {level: ["English"] for level in levels},
    })

    assert payload["levels"] == levels
    assert payload["streams_by_level"]["Baby Class"] == ["A"]

def test_setup_status_resolves_verified_active_staff_members(monkeypatch):
    from backend.jumuiya.elimu import services

    school = {"_id": "school-1", "owner_user_id": "owner-1"}
    seen = []
    monkeypatch.setattr(
        services.school_verification,
        "require_accessible_school",
        lambda user_id: seen.append(user_id) or school,
    )

    assert services._school_document_for_setup("teacher-1") is school
    assert seen == ["teacher-1"]


def test_setup_write_access_is_limited_to_owner_and_active_principal(monkeypatch):
    from backend.jumuiya.core.errors import APIError
    from backend.jumuiya.elimu import services

    school = {"_id": "school-1", "owner_user_id": "owner-1"}
    monkeypatch.setattr(
        services.school_verification,
        "require_accessible_school",
        lambda _user_id: school,
    )

    class MembershipCollection:
        def find_one(self, query):
            if query.get("user_id") == "principal-1" and query.get("role") == "principal":
                return {"user_id": "principal-1", "status": "active"}
            return None

    monkeypatch.setattr(
        services,
        "collection",
        lambda name: MembershipCollection() if name == "jumuiya_elimu_school_members" else None,
    )

    assert services.require_school_setup_access("owner-1") is school
    assert services.require_school_setup_access("principal-1") is school
    try:
        services.require_school_setup_access("teacher-1")
    except APIError as exc:
        assert exc.status_code == 403
        assert exc.code == "school_setup_forbidden"
    else:
        raise AssertionError("A teacher must not gain school setup write access")
