from __future__ import annotations

import ast
import sys
import types
from pathlib import Path


# Import Community routes without requiring a live MongoDB connection.
if "backend.db" not in sys.modules:
    _test_db_module = types.ModuleType("backend.db")

    class _ImportOnlyCollection:
        def __init__(self, name):
            self.name = name

    class _ImportOnlyDatabase:
        def __getitem__(self, name):
            return _ImportOnlyCollection(name)

        def get_collection(self, name):
            return _ImportOnlyCollection(name)

    _test_db_module.db = _ImportOnlyDatabase()
    _test_db_module.get_db = lambda: _test_db_module.db
    sys.modules["backend.db"] = _test_db_module

from backend.jumuiya.community import discovery, routes


def test_discovery_route_module_is_valid_python():
    source = Path(routes.__file__).read_text(encoding="utf-8")
    ast.parse(source)


def test_cross_hub_candidate_builder_uses_verified_marketplace_service(monkeypatch):
    monkeypatch.setattr(
        routes,
        "feed_candidates",
        lambda *args, **kwargs: [] if kwargs.get("hub") == "biashara" else [
            {
                "id": "post:1",
                "entity_type": "post",
                "type": "discussion",
                "hub": "community",
                "title": "Tomato growing discussion",
            }
        ],
    )
    calls = []

    def fake_listings(*, user_id, hub, category):
        calls.append((user_id, hub, category))
        if hub is not None:
            return []
        return [{
            "id": "listing-123",
            "title": "Fresh tomatoes",
            "description": "Fresh produce from a local seller.",
            "hub": "biashara",
            "category": "produce",
            "location": "Mombasa",
            "price": 120,
            "currency": "KES",
            "unit": "kg",
            "quantity_available": 20,
            "seller_phone": "+254700000000",
            "seller_email": "private@example.test",
            "seller_user_id": "seller-123",
        }]

    monkeypatch.setattr(routes.marketplace_services, "listings", fake_listings)
    candidates = routes.discovery_cross_hub_candidates(
        "viewer-1",
        query="tomato",
        hubs=["biashara"],
        limit=20,
    )

    assert calls == [("viewer-1", None, None)]
    assert len(candidates) == 1
    listing = candidates[0]
    assert listing["id"] == "listing:listing-123"
    assert listing["entity_type"] == "product"
    assert listing["hub"] == "biashara"
    assert listing["title"] == "Fresh tomatoes"
    assert listing["price"] == 120
    assert "seller_phone" not in listing
    assert "seller_email" not in listing
    assert "seller_user_id" not in listing


def test_unified_discovery_ranks_real_marketplace_products_and_people():
    candidates = [
        {
            "id": "listing:listing-1",
            "entity_id": "listing-1",
            "entity_type": "product",
            "type": "offer",
            "post_type": "offer",
            "hub": "biashara",
            "title": "Fresh tomatoes",
            "description": "Tomatoes available by the kilogram.",
            "source": {"hub": "biashara", "type": "listing", "id": "listing-1"},
        },
        {
            "id": "member:user-1",
            "entity_id": "user-1",
            "entity_type": "person",
            "type": "person",
            "hub": "community",
            "title": "Tomato farmer",
            "name": "Tomato farmer",
            "source": {"hub": "community", "type": "member", "id": "user-1"},
        },
    ]

    results = discovery.build_discovery(
        candidates,
        query="tomato",
        intent="buy",
        entity_types=["product"],
        hubs=["biashara"],
        limit=10,
    )

    assert len(results) == 1
    assert results[0]["entity_id"] == "listing-1"
    assert results[0]["entity_type"] == "product"
    assert results[0]["source"]["type"] == "listing"


def test_member_candidates_are_not_returned_for_unrelated_hub_filter(monkeypatch):
    monkeypatch.setattr(routes, "feed_candidates", lambda *args, **kwargs: [])
    monkeypatch.setattr(routes.marketplace_services, "listings", lambda **kwargs: [])
    candidates = routes.discovery_cross_hub_candidates(
        "viewer-1",
        query="",
        hubs=["shamba"],
        limit=10,
    )
    assert candidates == []
