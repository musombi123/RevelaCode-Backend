from __future__ import annotations

import sys
import types
from datetime import datetime, timezone

from flask import Flask, g, jsonify

if "backend.db" not in sys.modules:
    module = types.ModuleType("backend.db")
    module.db = object()
    module.get_db = lambda: module.db
    sys.modules["backend.db"] = module

from backend.jumuiya.core.errors import APIError
from backend.jumuiya.calendar import routes


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def sort(self, *_args):
        return self
    def limit(self, *_args):
        return self
    def __iter__(self):
        return iter(self.rows)


class FakeCollection:
    def __init__(self):
        self.rows = {}
    def find(self, query):
        return Cursor([row for row in self.rows.values() if row.get("user_id") == query["user_id"]])
    def find_one(self, query):
        row = self.rows.get(query.get("_id"))
        return row if row and row.get("user_id") == query.get("user_id") else None
    def insert_one(self, document):
        from bson import ObjectId
        oid = ObjectId()
        self.rows[oid] = dict(document, _id=oid)
        return types.SimpleNamespace(inserted_id=oid)
    def update_one(self, query, update):
        self.rows[query["_id"]].update(update["$set"])
    def delete_one(self, query):
        self.rows.pop(query["_id"], None)


def client(user_id="member-123"):
    app = Flask(__name__)
    app.register_blueprint(routes.calendar_bp, url_prefix="/api/jumuiya/calendar")
    @app.before_request
    def attach_user():
        g.jumuiya_user = {"id": user_id}
    @app.errorhandler(APIError)
    def handle_api_error(error):
        return jsonify(success=False, error={"code": error.code, "message": error.message}), error.status_code
    return app.test_client()


def payload():
    return {
        "title": "Project review",
        "category": "biashara",
        "start_at": "2026-12-14T09:00:00+03:00",
        "end_at": "2026-12-14T10:00:00+03:00",
        "reminder_minutes": 15,
    }


def test_calendar_create_and_list_are_scoped_to_authenticated_user(monkeypatch):
    store = FakeCollection()
    monkeypatch.setattr(routes, "collection", lambda _name: store)
    response = client().post("/api/jumuiya/calendar/events", json=payload())
    assert response.status_code == 200
    event = response.get_json()["data"]["event"]
    assert event["title"] == "Project review"
    assert event["category"] == "biashara"
    assert event["user_id"] == "member-123"

    listed = client().get("/api/jumuiya/calendar/events")
    assert listed.status_code == 200
    assert len(listed.get_json()["data"]["events"]) == 1
    assert client("another-user").get("/api/jumuiya/calendar/events").get_json()["data"]["events"] == []


def test_calendar_list_survives_notification_store_failure_and_retries_reminder(monkeypatch):
    store = FakeCollection()
    monkeypatch.setattr(routes, "collection", lambda _name: store)
    created = client().post("/api/jumuiya/calendar/events", json=payload())
    assert created.status_code == 200

    def unavailable_notification_store(*_args, **_kwargs):
        raise RuntimeError("notification database unavailable")

    monkeypatch.setattr(routes, "notify", unavailable_notification_store)
    listed = client().get("/api/jumuiya/calendar/events")

    assert listed.status_code == 200
    saved = next(iter(store.rows.values()))
    assert "reminder_sent_at" not in saved


def test_calendar_rejects_invalid_time_range(monkeypatch):
    store = FakeCollection()
    monkeypatch.setattr(routes, "collection", lambda _name: store)
    data = payload()
    data["end_at"] = data["start_at"]
    response = client().post("/api/jumuiya/calendar/events", json=data)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "calendar_time_order_invalid"


def test_calendar_event_cannot_be_read_or_changed_by_another_user(monkeypatch):
    store = FakeCollection()
    monkeypatch.setattr(routes, "collection", lambda _name: store)
    created = client().post("/api/jumuiya/calendar/events", json=payload()).get_json()["data"]["event"]
    response = client("another-user").patch(
        f"/api/jumuiya/calendar/events/{created['id']}",
        json={"title": "Hijacked"},
    )
    assert response.status_code == 404
    assert store.rows[next(iter(store.rows))]["title"] == "Project review"
