from datetime import date

from backend.jumuiya.elimu import fee_monitoring


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    def skip(self, amount):
        self.rows = self.rows[amount:]
        return self

    def limit(self, amount):
        return self.rows[:amount]


class FakeCollection:
    def __init__(self, name, state):
        self.name = name
        self.state = state

    def find(self, query):
        return Cursor(self.state.get(self.name, []))

    def count_documents(self, _query):
        return len(self.state.get(self.name, []))

    def find_one(self, _query):
        return self.state.get("monitor_state")

    def update_one(self, _query, update, upsert=False):
        self.state["monitor_state"] = {"_id": "daily_fee_monitor", **update.get("$set", {})}

    def insert_one(self, record):
        if record["_id"] in self.state["reminder_ids"]:
            from pymongo.errors import DuplicateKeyError
            raise DuplicateKeyError("duplicate reminder")
        self.state["reminder_ids"].add(record["_id"])
        self.state["inserted"].append(record)
        return type("InsertResult", (), {"inserted_id": record["_id"]})()


def setup_monitor(monkeypatch):
    state = {
        fee_monitoring.SCHOOLS: [{"_id": "school-1", "name": "Jumuiya Academy"}],
        fee_monitoring.STUDENTS: [{
            "_id": "student-1",
            "school_id": "school-1",
            "admission_number": "JA-001",
            "full_name": "Learner One",
            "guardian_phone": "0712345678",
        }],
        fee_monitoring.FEES: [{
            "_id": "fee-1",
            "school_id": "school-1",
            "student_id": "student-1",
            "amount": 10000,
            "amount_paid": 2500,
            "due_date": "2026-12-01",
        }],
        "reminder_ids": set(),
        "inserted": [],
        "monitor_state": None,
    }
    monkeypatch.setattr(
        fee_monitoring,
        "collection",
        lambda name: FakeCollection(name, state),
    )
    monkeypatch.setattr(
        "backend.jumuiya.elimu.finance_routes._student_fee_status",
        lambda student, rows: {
            "fee_records": 1,
            "student_id": "student-1",
            "admission_number": "JA-001",
            "student_name": "Learner One",
            "amount_required": 10000.0,
            "amount_paid": 2500.0,
            "balance": 7500.0,
        },
    )
    return state


def test_fee_monitor_creates_bursar_approval_draft_without_sending(monkeypatch):
    state = setup_monitor(monkeypatch)

    result = fee_monitoring.run_fee_monitoring_cycle(today=date(2026, 12, 8))

    assert result["drafts_created"] == 1
    assert result["delivery_performed"] is False
    assert len(state["inserted"]) == 1
    draft = state["inserted"][0]
    assert draft["status"] == "awaiting_approval"
    assert draft["approval_required"] is True
    assert draft["channels_sent"] == []
    assert draft["whatsapp_delivery_status"] == "approval_required"
    assert draft["manual_whatsapp_url"].startswith("https://wa.me/254712345678")
    assert draft["balance"] == 7500.0
    assert draft["overdue_fee_items"][0]["fee_id"] == "fee-1"


def test_fee_monitor_is_idempotent_for_same_school_student_and_day(monkeypatch):
    state = setup_monitor(monkeypatch)

    first = fee_monitoring.run_fee_monitoring_cycle(today=date(2026, 12, 8))
    second = fee_monitoring.run_fee_monitoring_cycle(today=date(2026, 12, 8))

    assert first["drafts_created"] == 1
    assert second["drafts_created"] == 0
    assert len(state["inserted"]) == 1


def test_fee_monitor_ignores_fees_not_yet_overdue(monkeypatch):
    state = setup_monitor(monkeypatch)
    state[fee_monitoring.FEES][0]["due_date"] = "2026-12-10"

    result = fee_monitoring.run_fee_monitoring_cycle(today=date(2026, 12, 8))

    assert result["drafts_created"] == 0
    assert state["inserted"] == []
