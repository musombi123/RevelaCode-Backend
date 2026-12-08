from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from backend.jumuiya.elimu.inventory import services as inventory
from backend.jumuiya.elimu.library import services as library


class FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    @contextmanager
    def start_transaction(self):
        yield self


class FakeCollection:
    def __init__(self, *, updated=None, inserted_id="inserted-1", existing=None):
        self.updated = updated
        self.inserted_id = inserted_id
        self.existing = existing
        self.calls = []

    def insert_one(self, document, **kwargs):
        self.calls.append(("insert_one", document, kwargs))
        return SimpleNamespace(inserted_id=self.inserted_id)

    def find_one_and_update(self, query, update, **kwargs):
        self.calls.append(("find_one_and_update", query, update, kwargs))
        return self.updated

    def find_one(self, query, **kwargs):
        self.calls.append(("find_one", query, kwargs))
        return self.existing


def _session_patch(module):
    return patch.object(module.client, "start_session", return_value=FakeSession())


def test_inventory_movement_updates_balance_and_ledger_in_one_session():
    item_id = "item-123"
    item_doc = {"_id": item_id, "name": "Maize", "unit": "kg", "quantity": 8}
    items = FakeCollection(updated=item_doc)
    movements = FakeCollection()
    collections = {inventory.ITEMS: items, inventory.MOVEMENTS: movements}

    with patch.object(inventory, "_member", return_value=({}, "school-1")), \
         patch.object(inventory, "collection", side_effect=lambda name: collections[name]), \
         _session_patch(inventory):
        result = inventory.record_movement(
            "user-1",
            {"item_id": item_id, "movement_type": "receive", "quantity": 3},
        )

    assert result["item"]["quantity"] == 8
    assert items.calls[0][3]["session"] is not None
    assert movements.calls[0][2]["session"] is not None


def test_inventory_opening_balance_and_opening_movement_share_transaction():
    items = FakeCollection(inserted_id="item-new")
    movements = FakeCollection()
    collections = {inventory.ITEMS: items, inventory.MOVEMENTS: movements}

    with patch.object(inventory, "_member", return_value=({}, "school-1")), \
         patch.object(inventory, "collection", side_effect=lambda name: collections[name]), \
         _session_patch(inventory):
        result = inventory.create_item(
            "user-1",
            {"name": "Beans", "opening_quantity": 12},
        )

    assert result["item"]["id"] == "item-new"
    assert items.calls[0][2]["session"] is not None
    assert movements.calls[0][2]["session"] is not None


def test_library_issue_and_loan_insert_share_transaction():
    book_doc = {"_id": "book-1", "title": "Mathematics", "copies_available": 2}
    books = FakeCollection(updated=book_doc)
    loans = FakeCollection(inserted_id="loan-1")
    collections = {library.BOOKS: books, library.LOANS: loans}

    with patch.object(library, "_context", return_value=({}, "school-1")), \
         patch.object(library, "collection", side_effect=lambda name: collections[name]), \
         _session_patch(library):
        result = library.create_loan(
            "user-1",
            {"book_id": "book-1", "borrower_name": "Learner", "due_date": "2026-12-20"},
        )

    assert result["loan"]["id"] == "loan-1"
    assert books.calls[0][3]["session"] is not None
    assert loans.calls[0][2]["session"] is not None


def test_library_return_and_catalogue_restore_share_transaction():
    loan_doc = {"_id": "loan-1", "book_id": "book-1", "status": "returned"}
    book_doc = {"_id": "book-1", "copies_available": 3}
    loans = FakeCollection(updated=loan_doc)
    books = FakeCollection(updated=book_doc)
    collections = {library.BOOKS: books, library.LOANS: loans}

    with patch.object(library, "_context", return_value=({}, "school-1")), \
         patch.object(library, "collection", side_effect=lambda name: collections[name]), \
         _session_patch(library):
        result = library.return_loan("user-1", "loan-1", {})

    assert result["loan"]["status"] == "returned"
    assert loans.calls[0][3]["session"] is not None
    assert books.calls[0][3]["session"] is not None
