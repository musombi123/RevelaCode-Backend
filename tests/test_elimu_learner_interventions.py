from bson import ObjectId
import pytest

from backend.jumuiya.elimu import services
from backend.jumuiya.core.errors import APIError


class InsertResult:
    inserted_id = ObjectId()


class FakeCollection:
    def __init__(self, student=None, intervention=None):
        self.student = student
        self.intervention = intervention
        self.inserted = None
        self.updated = None

    def find_one(self, query):
        if "_id" in query and "school_id" in query:
            if query["_id"] == self.student.get("_id") and query["school_id"] == self.student.get("school_id"):
                return self.student
            if self.intervention and query["_id"] == self.intervention.get("_id"):
                return self.intervention
            return None
        return None

    def insert_one(self, document):
        self.inserted = document
        return InsertResult()

    def update_one(self, query, update):
        self.updated = (query, update)

    def sort(self, *_args):
        return self

    def limit(self, *_args):
        return self

    def find(self, query):
        return self


def test_create_intervention_requires_student_in_active_school(monkeypatch):
    student_id = ObjectId()
    student = {"_id": student_id, "school_id": "school-1", "full_name": "Amina", "admission_number": "JAA-01", "class_name": "Grade 4"}
    students = FakeCollection(student=student)
    interventions = FakeCollection()
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda name: students if name == services.STUDENTS else interventions)
    monkeypatch.setattr(services, "log_action", lambda *_args: None)

    result = services.create_learner_intervention("teacher-1", {
        "student_id": str(student_id), "title": "Mathematics support",
        "objective": "Improve fraction fluency", "subject": "Mathematics",
        "due_date": "2027-02-10",
    })

    assert result["student_name"] == "Amina"
    assert interventions.inserted["school_id"] == "school-1"
    assert interventions.inserted["status"] == "open"
    assert interventions.inserted["student_id"] == student_id


def test_create_intervention_rejects_student_from_another_school(monkeypatch):
    student_id = ObjectId()
    students = FakeCollection(student={"_id": student_id, "school_id": "school-2"})
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: students)

    with pytest.raises(APIError):
        services.create_learner_intervention("teacher-1", {
            "student_id": str(student_id), "title": "Support", "objective": "Improve reading",
        })


def test_create_intervention_rejects_invalid_due_date(monkeypatch):
    student_id = ObjectId()
    students = FakeCollection(student={"_id": student_id, "school_id": "school-1"})
    monkeypatch.setattr(services, "_school_document", lambda _user: {"_id": "school-1"})
    monkeypatch.setattr(services, "collection", lambda _name: students)

    with pytest.raises(APIError):
        services.create_learner_intervention("teacher-1", {
            "student_id": str(student_id), "title": "Support", "objective": "Improve reading",
            "due_date": "next Friday",
        })
