from backend.jumuiya.elimu.sync import engine


class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def limit(self, count):
        return FakeCursor(self.rows[:count])


class FakeCollection:
    def __init__(self, rows):
        self.rows = list(rows)
        self.queries = []

    def find(self, query):
        self.queries.append(query)
        matched = []
        for row in self.rows:
            if all(row.get(key) == value for key, value in query.items()):
                matched.append(row)
        return FakeCursor(matched)


def test_assessment_links_admission_number_and_class_to_school_ids(monkeypatch):
    student_id = "student-db-id"
    class_id = "class-db-id"
    students = FakeCollection([{
        "_id": student_id,
        "school_id": "school-a",
        "admission_number": "ADM-004",
        "student_user_id": "user-4",
        "full_name": "Amina Test",
        "class_id": class_id,
        "class_name": "Grade 4",
    }])
    classes = FakeCollection([{
        "_id": class_id,
        "school_id": "school-a",
        "name": "Grade 4",
        "code": "G4",
        "stream": "East",
    }])

    monkeypatch.setattr(
        engine,
        "_collection",
        lambda entity: {"students": students, "classes": classes}[entity],
    )

    result = engine._resolve_school_relationships(
        "school-a",
        "assessments",
        {
            "admission_number": "ADM-004",
            "class_name": "Grade 4",
            "assessment_name": "Term 1",
            "score": 76,
        },
    )

    assert result["student_id"] == student_id
    assert result["student_user_id"] == "user-4"
    assert result["class_id"] == class_id
    assert result["student_name"] == "Amina Test"
    assert result["class_name"] == "Grade 4"


def test_relationship_resolution_never_matches_another_school(monkeypatch):
    students = FakeCollection([{
        "_id": "foreign-student",
        "school_id": "school-b",
        "admission_number": "ADM-004",
        "full_name": "Other School Learner",
    }])
    monkeypatch.setattr(
        engine,
        "_collection",
        lambda entity: students,
    )

    try:
        engine._resolve_school_relationships(
            "school-a",
            "fees",
            {"admission_number": "ADM-004", "amount": 1000},
        )
    except ValueError as exc:
        assert "Could not link learner" in str(exc)
    else:
        raise AssertionError("A learner from another school must never be linked")


def test_ambiguous_student_reference_is_rejected(monkeypatch):
    students = FakeCollection([
        {"_id": "student-1", "school_id": "school-a", "admission_number": "ADM-004"},
        {"_id": "student-2", "school_id": "school-a", "admission_number": "ADM-004"},
    ])
    monkeypatch.setattr(
        engine,
        "_collection",
        lambda entity: students,
    )

    try:
        engine._resolve_school_relationships(
            "school-a",
            "attendance",
            {"admission_number": "ADM-004"},
        )
    except ValueError as exc:
        assert "Ambiguous students reference" in str(exc)
    else:
        raise AssertionError("Duplicate admission numbers must not be guessed")
