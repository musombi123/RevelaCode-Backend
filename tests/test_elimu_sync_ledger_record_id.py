from backend.jumuiya.elimu.sync import engine


class FakeLedgerCollection:
    def __init__(self):
        self.update = None
        self.document = None

    def update_one(self, query, update, upsert=False):
        self.update = update
        self.document = {
            **query,
            **update["$set"],
        }

    def find_one(self, query):
        return self.document


def _run_ledger_upsert(monkeypatch, existing, generated_id):
    ledger = FakeLedgerCollection()
    monkeypatch.setattr(engine, "collection", lambda name: ledger)
    monkeypatch.setattr(engine, "_ledger_find", lambda *args: existing)
    monkeypatch.setattr(
        engine,
        "record_doc",
        lambda *args, **kwargs: {"record_id": generated_id},
    )

    result = engine._ledger_upsert(
        "school-1",
        "students",
        "ADM-001",
        {"full_name": "Test Learner"},
        source="desktop",
        operation="upsert",
        revision=1,
    )
    return ledger, result


def test_ledger_upsert_preserves_existing_record_id_without_overlapping_paths(monkeypatch):
    existing = {
        "record_id": "stable-ledger-id",
        "connection_id": "connection-1",
        "source_record_id": "source-1",
        "created_at": "original-created-at",
    }

    ledger, result = _run_ledger_upsert(
        monkeypatch,
        existing,
        "must-not-be-used",
    )

    assert result["record_id"] == "stable-ledger-id"
    assert result["connection_id"] == "connection-1"
    assert result["source_record_id"] == "source-1"
    assert ledger.update["$set"]["record_id"] == "stable-ledger-id"
    assert "$setOnInsert" not in ledger.update


def test_ledger_upsert_generates_record_id_for_new_ledger_record(monkeypatch):
    ledger, result = _run_ledger_upsert(
        monkeypatch,
        None,
        "new-ledger-id",
    )

    assert result["record_id"] == "new-ledger-id"
    assert ledger.update["$set"]["record_id"] == "new-ledger-id"
    assert "$setOnInsert" not in ledger.update
