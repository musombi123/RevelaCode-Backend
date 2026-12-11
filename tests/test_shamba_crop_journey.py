from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from bson import ObjectId

from backend.jumuiya.shamba import services


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    def limit(self, count):
        return self.rows[:count]

    def __iter__(self):
        return iter(self.rows)


class FakeCollection:
    def __init__(self, rows):
        self.rows = deepcopy(rows)
        self.last_query = None

    def find(self, query):
        self.last_query = deepcopy(query)
        return Cursor([
            row for row in self.rows
            if all(row.get(key) == value for key, value in query.items())
        ])


def test_crop_journey_records_are_scoped_to_owner_farm_and_crop(monkeypatch):
    farm_id, crop_id = str(ObjectId()), str(ObjectId())
    rows = [
        {"_id": ObjectId(), "owner_user_id": "owner-1", "farm_id": farm_id, "crop_id": crop_id, "stage": "ploughing"},
        {"_id": ObjectId(), "owner_user_id": "owner-2", "farm_id": farm_id, "crop_id": crop_id, "stage": "planting"},
        {"_id": ObjectId(), "owner_user_id": "owner-1", "farm_id": "other-farm", "crop_id": crop_id, "stage": "harvesting"},
    ]
    store = FakeCollection(rows)
    monkeypatch.setattr(services, "get_farm", lambda user_id, requested_farm: {"id": requested_farm})
    monkeypatch.setattr(services, "_collection", lambda _name: store)

    result = services.list_crop_journey_records("owner-1", farm_id, crop_id)

    assert len(result) == 1
    assert result[0]["stage"] == "ploughing"
    assert store.last_query == {"owner_user_id": "owner-1", "farm_id": farm_id, "crop_id": crop_id}


def test_crop_tasks_are_scoped_to_authenticated_owner(monkeypatch):
    farm_id, crop_id = str(ObjectId()), str(ObjectId())
    rows = [
        {"_id": ObjectId(), "owner_user_id": "owner-1", "farm_id": farm_id, "crop_id": crop_id, "title": "Plough field"},
        {"_id": ObjectId(), "owner_user_id": "owner-2", "farm_id": farm_id, "crop_id": crop_id, "title": "Harvest maize"},
    ]
    store = FakeCollection(rows)
    monkeypatch.setattr(services, "get_farm", lambda user_id, requested_farm: {"id": requested_farm})
    monkeypatch.setattr(services, "_collection", lambda _name: store)

    result = services.list_crop_journey_tasks("owner-1", farm_id, crop_id)

    assert len(result) == 1
    assert result[0]["title"] == "Plough field"
    assert store.last_query["owner_user_id"] == "owner-1"
