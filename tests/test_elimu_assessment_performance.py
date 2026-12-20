from backend.jumuiya.elimu import services


class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, *_args):
        return self

    def skip(self, count):
        self.rows = self.rows[count:]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self


class FakeAssessments:
    def __init__(self):
        self.query = None
        self.pipeline_calls = []

    def count_documents(self, query):
        self.query = query
        return 121

    def find(self, query):
        self.query = query
        return FakeCursor([{"_id": "row-1", "school_id": "school-1"}])

    def distinct(self, field, query):
        assert query["school_id"] == "school-1"
        return {"academic_year": ["2027"], "term": ["Term 1"], "class_name": ["Grade 4"], "subject": ["Mathematics"], "assessment_name": ["Term 1 End Term"]}[field]

    def aggregate(self, pipeline):
        self.pipeline_calls.append(pipeline)
        if len(self.pipeline_calls) == 1:
            return [{"_id": None, "mean": 72.5, "learners": 20}]
        if len(self.pipeline_calls) == 2:
            return [
                {"_id": "Grade 4", "mean": 81.0, "learners": 10},
                {"_id": "Grade 3", "mean": 58.0, "learners": 10},
            ]
        return [{"_id": "Mathematics", "mean": 61.5, "records": 40}]


def test_assessment_performance_is_school_scoped_and_paginated(monkeypatch):
    fake = FakeAssessments()
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda name: fake)

    result = services.assessment_performance(
        "principal-1",
        academic_year="2027",
        term="Term 1",
        class_name="Grade 4",
        subject="Mathematics",
        assessment_name="Term 1 End Term",
        search="Amina",
        page=2,
        page_size=25,
    )

    assert result["pagination"] == {
        "page": 2,
        "page_size": 25,
        "total": 121,
        "pages": 5,
        "has_next": True,
        "has_previous": True,
    }
    assert result["analytics"]["overall_mean"] == 72.5
    assert result["analytics"]["learners_assessed"] == 20
    assert result["analytics"]["classes"][0]["class_name"] == "Grade 4"
    assert result["analytics"]["subjects"][0]["subject"] == "Mathematics"
    assert result["filter_options"]["academic_years"] == ["2027"]
    assert result["filter_options"]["subjects"] == ["Mathematics"]
    assert fake.query["school_id"] == "school-1"
    assert fake.query["academic_year"] == "2027"
    assert fake.query["term"] == "Term 1"
    assert fake.query["class_name"] == "Grade 4"
    assert fake.query["subject"] == "Mathematics"
    assert fake.query["assessment_name"] == "Term 1 End Term"
    assert fake.query["$or"][0]["student_name"]["$regex"] == "Amina"


def test_assessment_performance_caps_page_size_and_defaults_invalid_values(monkeypatch):
    fake = FakeAssessments()
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda name: fake)

    result = services.assessment_performance(
        "principal-1",
        page=0,
        page_size=1000,
    )

    assert result["pagination"]["page"] == 1
    assert result["pagination"]["page_size"] == 200
    assert result["pagination"]["pages"] == 1
