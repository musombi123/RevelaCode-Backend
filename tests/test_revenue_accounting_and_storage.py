from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.revenue import accounting, admin_routes, plans, storage, subscriptions


class FakeRows:
    def __init__(self):
        self.rows = []

    def create_index(self, *args, **kwargs):
        return None

    def find_one(self, query):
        return next((row for row in self.rows if all(row.get(k) == v for k, v in query.items())), None)

    def insert_one(self, document):
        saved = dict(document)
        saved["_id"] = f"journal-{len(self.rows) + 1}"
        self.rows.append(saved)
        return SimpleNamespace(inserted_id=saved["_id"])

    def count_documents(self, query):
        return len(self.rows)

    def find(self, query):
        return FakeCursor([row for row in self.rows if all(row.get(k) == v for k, v in query.items())])


class FakeCursor(list):
    def sort(self, *args, **kwargs):
        return self

    def skip(self, amount):
        return FakeCursor(self[amount:])

    def limit(self, amount):
        return FakeCursor(self[:amount])


@pytest.fixture
def journal_rows(monkeypatch):
    rows = FakeRows()
    monkeypatch.setattr(accounting, "collection", lambda name: rows)
    monkeypatch.setattr(accounting, "_INDEX_READY", False)
    return rows


def _payment_event():
    return {
        "provider": "mpesa",
        "provider_transaction_id": "QAB1234567",
        "user_id": "customer-1",
        "plan_code": "ai_plus",
        "amount": "199.00",
        "currency": "KES",
        "receipt": "QAB1234567",
    }


def test_verified_subscription_payment_posts_balanced_journal_once(journal_rows):
    event = _payment_event()
    plan = {"code": "ai_plus", "hub": "smart_ai"}
    subscription = {"_id": "subscription-1", "hub": "smart_ai"}

    first = accounting.post_subscription_payment(event, plan, subscription)
    replay = accounting.post_subscription_payment(event, plan, subscription)

    assert first["journal_number"] == replay["journal_number"]
    assert len(journal_rows.rows) == 1
    assert first["total_debits"] == first["total_credits"] == "199.00"
    assert first["entries"][0]["side"] == "debit"
    assert first["entries"][1]["side"] == "credit"
    assert first["entries"][0]["account_code"] == "1100"
    assert first["entries"][1]["account_code"] == "2200"


def test_accounting_journal_rejects_provider_reference_reuse_with_different_amount(journal_rows):
    event = _payment_event()
    accounting.post_subscription_payment(event, {"hub": "smart_ai"}, {"_id": "sub-1"})
    changed = {**event, "amount": "299.00"}

    with pytest.raises(accounting.AccountingJournalError):
        accounting.post_subscription_payment(changed, {"hub": "smart_ai"}, {"_id": "sub-1"})


@pytest.mark.parametrize(
    ("interval", "duration_days", "expected"),
    [("month", None, 30), ("term", 120, 120), ("year", None, 365)],
)
def test_subscription_duration_supports_month_term_and_year(interval, duration_days, expected):
    plan = {"interval": interval}
    if duration_days is not None:
        plan["duration_days"] = duration_days
    assert subscriptions.subscription_duration_days(plan) == expected


@pytest.mark.parametrize("days", [0, -1, 181, 999])
def test_subscription_term_duration_is_bounded(days):
    with pytest.raises(ValueError):
        subscriptions.subscription_duration_days({"interval": "term", "duration_days": days})


def test_approved_elimu_catalogue_publishes_new_prices_and_keeps_legacy_drafts(monkeypatch):
    monkeypatch.setattr(plans, "_load_overrides", lambda: {})
    catalogue = {item["code"]: item for item in plans.list_plans(hub="elimu")}

    approved_prices = {
        "elimu_small_monthly": "1500.00",
        "elimu_standard_monthly": "2500.00",
        "elimu_advanced_monthly": "4000.00",
        "elimu_small_term": "4500.00",
        "elimu_standard_term": "7500.00",
        "elimu_advanced_term": "12000.00",
        "elimu_small_annual": "12000.00",
        "elimu_standard_annual": "20000.00",
        "elimu_advanced_annual": "32000.00",
    }
    for code, amount in approved_prices.items():
        assert catalogue[code]["status"] == "available"
        assert catalogue[code]["amount"] == amount

    # Superseded legacy prices must remain unpublished and cannot appear as
    # competing live checkout options.
    for code in ("elimu_small", "elimu_standard", "elimu_advanced"):
        assert catalogue[code]["status"] == "proposed"


def test_ai_premium_catalogue_includes_cloud_storage_allowances(monkeypatch):
    monkeypatch.setattr(plans, "_load_overrides", lambda: {})
    catalogue = {item["code"]: item for item in plans.list_plans(hub="smart_ai")}
    assert catalogue["ai_plus"]["storage_quota_gb"] == 10
    assert catalogue["ai_pro"]["storage_quota_gb"] == 50


def test_plan_admin_accepts_term_interval_without_publishing(monkeypatch):
    monkeypatch.setattr(
        admin_routes,
        "get_plan",
        lambda code: None,
    )
    values = admin_routes._validate_plan_values({
        "code": "elimu_custom_term",
        "name": "Elimu Custom Term",
        "hub": "elimu",
        "amount": "6000",
        "interval": "term",
        "duration_days": 120,
        "status": "proposed",
        "features": ["School administration"],
    }, creating=True)
    assert values["interval"] == "term"
    assert values["duration_days"] == 120
    assert values["status"] == "proposed"



def test_storage_snapshot_defaults_to_local_and_exposes_active_plan_quota(monkeypatch):
    for key in ("CLOUDINARY_URL", "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"):
        monkeypatch.delenv(key, raising=False)
    active = {
        "plan_code": "ai_plus",
        "plan_snapshot": {"storage_quota_gb": 10},
        "ends_at": None,
    }
    monkeypatch.setattr(subscriptions, "_active_subscription", lambda *args, **kwargs: active)
    monkeypatch.setattr(subscriptions, "collection", lambda name: SimpleNamespace(find_one=lambda query: None))

    snapshot = subscriptions._storage_snapshot("customer-1")

    assert snapshot["mode"] == "local"
    assert snapshot["local_storage_available"] is True
    assert snapshot["cloud_storage_entitled"] is True
    assert snapshot["cloud_storage_available"] is False
    assert snapshot["cloud_quota_gb"] == 10
    assert snapshot["provider_configured"] is False


def test_storage_snapshot_does_not_enable_cloud_without_quota(monkeypatch):
    active = {
        "plan_code": "legacy_ai_plan",
        "plan_snapshot": {"storage_quota_gb": 0},
        "ends_at": None,
    }
    monkeypatch.setattr(subscriptions, "_active_subscription", lambda *args, **kwargs: active)
    monkeypatch.setattr(subscriptions, "collection", lambda name: SimpleNamespace(find_one=lambda query: {"mode": "cloud"}))

    snapshot = subscriptions._storage_snapshot("customer-1")

    assert snapshot["mode"] == "local"
    assert snapshot["cloud_storage_entitled"] is False
    assert snapshot["cloud_storage_available"] is False
    assert snapshot["cloud_quota_gb"] == 0



def test_admin_created_plan_preserves_term_duration_and_storage_quota(monkeypatch):
    monkeypatch.setattr(plans, "_load_overrides", lambda: {
        "custom_ai_term": {
            "code": "custom_ai_term",
            "name": "Custom AI Term",
            "hub": "smart_ai",
            "amount": "999.00",
            "interval": "term",
            "duration_days": 90,
            "storage_quota_gb": 25,
            "status": "proposed",
            "features": ["Custom AI access"],
        }
    })
    plan = next(item for item in plans.list_plans() if item["code"] == "custom_ai_term")
    assert plan["duration_days"] == 90
    assert plan["storage_quota_gb"] == 25



def test_paid_community_term_plan_is_rejected():
    with pytest.raises(ValueError, match="Community is permanently free"):
        admin_routes._validate_plan_values({
            "code": "community_term",
            "name": "Community Term",
            "hub": "community",
            "amount": "100",
            "interval": "term",
            "duration_days": 120,
            "status": "proposed",
            "features": ["Community access"],
        }, creating=True)



def test_cloudinary_storage_requires_all_backend_credentials(monkeypatch):
    for key in ("CLOUDINARY_URL", "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"):
        monkeypatch.delenv(key, raising=False)
    assert storage.cloudinary_storage_configured() is False
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "example")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "key")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "secret")
    assert storage.cloudinary_storage_configured() is True


def test_storage_snapshot_enables_cloud_only_with_entitlement_and_provider(monkeypatch):
    active = {
        "plan_code": "ai_plus",
        "plan_snapshot": {"storage_quota_gb": 10},
        "ends_at": None,
    }
    monkeypatch.setattr(subscriptions, "_active_subscription", lambda *args, **kwargs: active)
    monkeypatch.setattr(subscriptions, "collection", lambda name: SimpleNamespace(find_one=lambda query: {"mode": "cloud"}))
    monkeypatch.setenv("CLOUDINARY_CLOUD_NAME", "example")
    monkeypatch.setenv("CLOUDINARY_API_KEY", "key")
    monkeypatch.setenv("CLOUDINARY_API_SECRET", "secret")

    snapshot = subscriptions._storage_snapshot("customer-1")

    assert snapshot["mode"] == "cloud"
    assert snapshot["cloud_storage_entitled"] is True
    assert snapshot["cloud_storage_available"] is True
    assert snapshot["provider"] == "cloudinary"


class FakeUsageCollection:
    def __init__(self):
        self.row = None

    def update_one(self, query, update, upsert=False):
        if self.row is None and upsert:
            self.row = {"user_id": query["user_id"], "used_bytes": update["$setOnInsert"]["used_bytes"]}

    def find_one_and_update(self, query, update, return_document=None):
        if self.row is None:
            return None
        increment = int(update["$inc"]["used_bytes"])
        maximum = int(query["$expr"]["$lte"][1])
        if self.row["used_bytes"] + increment > maximum:
            return None
        self.row["used_bytes"] += increment
        return dict(self.row)


def test_storage_quota_reservation_is_atomic_and_enforces_limit(monkeypatch):
    usage = FakeUsageCollection()
    monkeypatch.setattr(storage, "collection", lambda name: usage)

    assert storage._reserve_quota("customer-1", 700, 1000) == 700
    assert storage._reserve_quota("customer-1", 300, 1000) == 1000
    with pytest.raises(Exception) as error:
        storage._reserve_quota("customer-1", 1, 1000)
    assert getattr(error.value, "code", None) == "cloud_storage_quota_exceeded"
    assert usage.row["used_bytes"] == 1000


def test_storage_file_metadata_does_not_expose_provider_url_or_public_id():
    document = {
        "_id": "file-1",
        "file_name": "statement.pdf",
        "kind": "document",
        "mime_type": "application/pdf",
        "format": "pdf",
        "size_bytes": 512,
        "public_id": "revelacode/private-storage/private-asset",
        "secure_url": "https://res.cloudinary.com/example/raw/authenticated/private-asset.pdf",
    }
    public = storage._public_file(document)
    assert "public_id" not in public
    assert "secure_url" not in public
