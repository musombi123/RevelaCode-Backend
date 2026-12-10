from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from backend.jumuiya.elimu import permissions


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def sort(self, *_args, **_kwargs):
        return self

    def limit(self, count):
        self.documents = self.documents[:count]
        return self

    def __iter__(self):
        return iter(self.documents)


class FakeCollection:
    def __init__(self, documents=None):
        self.documents = [deepcopy(item) for item in (documents or [])]

    @staticmethod
    def _matches(document, query):
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict):
                if "$exists" in expected and (key in document) != expected["$exists"]:
                    return False
                if "$nin" in expected and actual in expected["$nin"]:
                    return False
                if "$ne" in expected and actual == expected["$ne"]:
                    return False
            elif actual != expected:
                return False
        return True

    def find_one(self, query, **_kwargs):
        return next(
            (deepcopy(item) for item in self.documents if self._matches(item, query)),
            None,
        )

    def find(self, query):
        return FakeCursor(
            [deepcopy(item) for item in self.documents if self._matches(item, query)]
        )

    def insert_one(self, document):
        stored = deepcopy(document)
        stored["_id"] = "new-owner-membership"
        self.documents.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])


def _install_collections(monkeypatch, *, schools, members):
    collections = {
        permissions.SCHOOLS: FakeCollection(schools),
        permissions.MEMBERS: FakeCollection(members),
    }
    monkeypatch.setattr(
        permissions,
        "collection",
        lambda name: collections[name],
    )
    return collections


def test_owner_school_takes_precedence_over_orphan_membership(monkeypatch):
    collections = _install_collections(
        monkeypatch,
        schools=[
            {
                "_id": "muiya-school-id",
                "owner_user_id": "owner-1",
                "name": "Muiya Academy",
                "status": "active",
                "verification_status": "verified",
            }
        ],
        members=[
            {
                "_id": "legacy-orphan",
                "user_id": "owner-1",
                "role": "owner",
                "status": "active",
                # Legacy defect: school_id is missing.
            }
        ],
    )

    monkeypatch.setattr(permissions, "is_platform_super_admin", lambda: False)
    member = permissions.authorize("owner-1", "staff.invite")

    assert member["school_id"] == "muiya-school-id"
    assert member["role"] == permissions.ROLE_OWNER
    assert member["status"] == "active"
    assert any(
        item.get("school_id") == "muiya-school-id"
        and item.get("user_id") == "owner-1"
        for item in collections[permissions.MEMBERS].documents
    )


def test_orphan_membership_is_not_returned_for_non_owner(monkeypatch):
    _install_collections(
        monkeypatch,
        schools=[],
        members=[
            {
                "_id": "legacy-orphan",
                "user_id": "staff-1",
                "role": "teacher",
                "status": "active",
                # Legacy defect: school_id is missing.
            }
        ],
    )

    assert permissions.get_membership("staff-1") is None


def test_valid_active_school_membership_is_preserved(monkeypatch):
    _install_collections(
        monkeypatch,
        schools=[],
        members=[
            {
                "_id": "staff-membership",
                "user_id": "teacher-1",
                "school_id": "muiya-school-id",
                "role": "teacher",
                "status": "active",
            }
        ],
    )

    member = permissions.get_membership("teacher-1")

    assert member["school_id"] == "muiya-school-id"
    assert member["role"] == "teacher"


def test_platform_super_admin_without_selected_school_uses_real_membership(monkeypatch):
    _install_collections(
        monkeypatch,
        schools=[],
        members=[
            {
                "_id": "principal-membership",
                "user_id": "admin-1",
                "school_id": "jumuiya-academy",
                "role": "principal",
                "status": "active",
            }
        ],
    )
    monkeypatch.setattr(permissions, "is_platform_super_admin", lambda: True)
    monkeypatch.setattr(permissions, "current_user_id", lambda: "admin-1")

    member = permissions.authorize("admin-1", "staff.view")

    assert member["school_id"] == "jumuiya-academy"
    assert member["role"] == permissions.ROLE_PRINCIPAL
    assert member.get("is_platform_admin") is not True


def test_platform_super_admin_with_explicit_school_gets_tenant_scoped_admin_context(monkeypatch):
    _install_collections(monkeypatch, schools=[], members=[])
    monkeypatch.setattr(permissions, "is_platform_super_admin", lambda: True)
    monkeypatch.setattr(permissions, "current_user_id", lambda: "admin-1")

    member = permissions.authorize(
        "admin-1",
        "staff.view",
        "selected-school",
    )

    assert member["school_id"] == "selected-school"
    assert member["role"] == permissions.ROLE_OWNER
    assert member["is_platform_admin"] is True
