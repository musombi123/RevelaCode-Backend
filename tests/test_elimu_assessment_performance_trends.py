from backend.jumuiya.elimu import services


class FakeTrendCollection:
    def __init__(self):
        self.pipelines = []

    def aggregate(self, pipeline):
        self.pipelines.append(pipeline)
        if len(self.pipelines) == 1:
            return [
                {"_id": {"year": "2026/2027", "term": "Term 1"}, "mean": 62.5, "learners": 20, "records": 60},
                {"_id": {"year": "2026/2027", "term": "Term 2"}, "mean": 71.25, "learners": 22, "records": 66},
            ]
        if len(self.pipelines) == 2:
            return [
                {"_id": {"year": "2026/2027", "term": "Term 1", "class": "Grade 4"}, "mean": 55, "learners": 10},
                {"_id": {"year": "2026/2027", "term": "Term 2", "class": "Grade 4"}, "mean": 68, "learners": 11},
            ]
        return [
            {"_id": {"year": "2026/2027", "term": "Term 1", "subject": "Mathematics"}, "mean": 49, "learners": 20},
            {"_id": {"year": "2026/2027", "term": "Term 2", "subject": "Mathematics"}, "mean": 61, "learners": 22},
        ]


def test_assessment_trends_are_school_scoped_and_learner_balanced(monkeypatch):
    fake = FakeTrendCollection()
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: fake)

    result = services.assessment_performance_trends(
        "principal-1",
        class_name="Grade 4",
        subject="Mathematics",
    )

    assert len(fake.pipelines) == 3
    for pipeline in fake.pipelines:
        assert pipeline[0]["$match"]["school_id"] == "school-1"
        assert pipeline[0]["$match"]["class_name"] == "Grade 4"
        assert pipeline[0]["$match"]["subject"] == "Mathematics"
        assert any("$convert" in str(stage) for stage in pipeline)

    assert result["periods"][0]["mean"] == 62.5
    assert result["periods"][1]["mean"] == 71.25
    assert result["summary"] == {
        "periods_recorded": 2,
        "latest_mean": 71.25,
        "previous_mean": 62.5,
        "change_percentage_points": 8.75,
        "direction": "improving",
    }
    assert result["class_trends"][1]["mean"] == 68
    assert result["subject_trends"][1]["mean"] == 61


def test_assessment_trends_without_history_report_insufficient_history(monkeypatch):
    fake = FakeTrendCollection()
    fake.aggregate = lambda _pipeline: []
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: fake)

    result = services.assessment_performance_trends("principal-1")

    assert result["periods"] == []
    assert result["summary"]["direction"] == "insufficient_history"
    assert result["summary"]["change_percentage_points"] is None
