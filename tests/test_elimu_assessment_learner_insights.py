from backend.jumuiya.elimu import services


class FakeLearnerInsightsCollection:
    def __init__(self, rows):
        self.rows = rows
        self.pipeline = None

    def aggregate(self, pipeline):
        self.pipeline = pipeline
        return self.rows


def test_learner_insights_are_school_scoped_and_compare_periods(monkeypatch):
    fake = FakeLearnerInsightsCollection([
        {"_id": {"learner": "student-1", "year": "2026/2027", "term": "Term 1", "subject": "Mathematics"},
         "mean": 68, "records": 2, "student_id": "student-1", "student_name": "Amina Otieno",
         "admission_number": "JAA-001", "class_name": "Grade 4"},
        {"_id": {"learner": "student-1", "year": "2026/2027", "term": "Term 1", "subject": "English"},
         "mean": 72, "records": 2, "student_id": "student-1", "student_name": "Amina Otieno",
         "admission_number": "JAA-001", "class_name": "Grade 4"},
        {"_id": {"learner": "student-1", "year": "2026/2027", "term": "Term 2", "subject": "Mathematics"},
         "mean": 45, "records": 2, "student_id": "student-1", "student_name": "Amina Otieno",
         "admission_number": "JAA-001", "class_name": "Grade 4"},
        {"_id": {"learner": "student-1", "year": "2026/2027", "term": "Term 2", "subject": "English"},
         "mean": 55, "records": 2, "student_id": "student-1", "student_name": "Amina Otieno",
         "admission_number": "JAA-001", "class_name": "Grade 4"},
        {"_id": {"learner": "student-2", "year": "2026/2027", "term": "Term 2", "subject": "Mathematics"},
         "mean": 82, "records": 1, "student_id": "student-2", "student_name": "Brian K.",
         "admission_number": "JAA-002", "class_name": "Grade 4"},
    ])
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: fake)

    result = services.assessment_learner_insights(
        "principal-1",
        class_name="Grade 4",
        page=1,
        page_size=10,
        reference_threshold=50,
    )

    assert fake.pipeline[0]["$match"] == {"school_id": "school-1", "class_name": "Grade 4"}
    assert fake.pipeline[1]["$addFields"]["_analysis_percentage"]["$ifNull"]
    assert result["pagination"]["total"] == 2
    amina = next(item for item in result["learners"] if item["admission_number"] == "JAA-001")
    assert amina["periods"][0]["mean"] == 70
    assert amina["periods"][1]["mean"] == 50
    assert amina["change_percentage_points"] == -20
    assert amina["status"] == "needs_review"
    assert amina["subjects"][0]["declining"] is True
    assert result["summary"]["needs_review"] == 1


def test_learner_insights_report_insufficient_history_without_inventing_trend(monkeypatch):
    fake = FakeLearnerInsightsCollection([
        {"_id": {"learner": "student-1", "year": "2027", "term": "Term 1", "subject": "Science"},
         "mean": 76, "records": 1, "student_id": "student-1", "student_name": "Amina",
         "admission_number": "JAA-001", "class_name": "Grade 4"},
    ])
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: fake)

    result = services.assessment_learner_insights("principal-1")

    learner = result["learners"][0]
    assert learner["status"] == "insufficient_history"
    assert learner["change_percentage_points"] is None
    assert learner["below_reference"] is False


def test_learner_insights_keep_unlinked_records_distinct(monkeypatch):
    fake = FakeLearnerInsightsCollection([
        {"_id": {"learner": "assessment-row-1", "year": "2027", "term": "Term 1", "subject": "Math"},
         "mean": 60, "records": 1, "student_name": "Name not recorded"},
        {"_id": {"learner": "assessment-row-2", "year": "2027", "term": "Term 1", "subject": "Math"},
         "mean": 65, "records": 1, "student_name": "Name not recorded"},
    ])
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: fake)

    result = services.assessment_learner_insights("principal-1")

    assert result["pagination"]["total"] == 2
    assert all(item["student_id"] is None for item in result["learners"])
