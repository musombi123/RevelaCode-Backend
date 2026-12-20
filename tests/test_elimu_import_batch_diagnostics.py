from backend.jumuiya.elimu.sync import bulk_import


class _Cursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def sort(self, key, direction):
        self.rows.sort(key=lambda row: row.get(key, 0), reverse=direction < 0)
        return self

    def skip(self, count):
        self.rows = self.rows[count:]
        return self

    def limit(self, count):
        self.rows = self.rows[:count]
        return self

    def __iter__(self):
        return iter(self.rows)


class _Collection:
    def __init__(self, rows):
        self.rows = rows
        self.last_query = None
        self.last_projection = None

    def count_documents(self, query):
        self.last_query = query
        return len([row for row in self.rows if all(row.get(k) == v for k, v in query.items())])

    def find(self, query, projection):
        self.last_query = query
        self.last_projection = projection
        rows = [
            {key: value for key, value in row.items() if key in projection and projection[key]}
            for row in self.rows
            if all(row.get(k) == v for k, v in query.items())
        ]
        return _Cursor(rows)


def test_safe_record_results_keeps_row_errors_without_source_values():
    result = {
        "items": [
            {"index": 0, "status": "created", "entity_key": "JA-001"},
            {"index": 1, "status": "error", "entity_key": "JA-002", "error": "Invalid date value"},
            {"index": 2, "status": "conflict", "fields": ["guardian_phone"]},
        ]
    }

    safe = bulk_import._safe_record_results(result)

    assert safe == [
        {"row": 1, "status": "created"},
        {"row": 2, "status": "error", "error": "Invalid date value"},
        {"row": 3, "status": "conflict", "fields": ["guardian_phone"]},
    ]
    assert all("entity_key" not in item for item in safe)
    assert all("record" not in item for item in safe)


def test_safe_record_results_bounds_error_text_and_ignores_invalid_items():
    safe = bulk_import._safe_record_results({
        "items": [None, {"index": 0, "status": "error", "error": "x" * 900}]
    })

    assert len(safe) == 1
    assert len(safe[0]["error"]) == 600


def test_import_batch_details_are_school_scoped_and_paginated(monkeypatch):
    rows = [
        {"import_id": "imp-1", "school_id": "school-1", "sequence": 1, "entity_type": "students", "status": "completed", "record_count": 2},
        {"import_id": "imp-1", "school_id": "school-1", "sequence": 2, "entity_type": "students", "status": "failed", "record_count": 1},
        {"import_id": "imp-1", "school_id": "school-2", "sequence": 3, "entity_type": "students", "status": "completed", "record_count": 1},
    ]
    fake_collection = _Collection(rows)
    monkeypatch.setattr(bulk_import, "_authorize_school", lambda user_id: "school-1")
    monkeypatch.setattr(bulk_import, "_get_manifest", lambda school_id, import_id: {
        "import_id": import_id, "status": "paused"
    })
    monkeypatch.setattr(bulk_import, "collection", lambda name: fake_collection)

    result = bulk_import.import_batch_details("user-1", "imp-1", offset=1, limit=1)

    assert result["total_batches"] == 2
    assert result["offset"] == 1
    assert result["has_more"] is False
    assert len(result["batches"]) == 1
    assert result["batches"][0]["sequence"] == 2
    assert fake_collection.last_query == {"import_id": "imp-1", "school_id": "school-1"}
    assert "records" not in fake_collection.last_projection
