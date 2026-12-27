from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from backend.jumuiya.elimu import permissions
from backend.revenue import subscriptions


def _school_subscription(now):
    return {
        "_id": "school-subscription-1",
        "user_id": "payer-1",
        "owner_type": "school",
        "owner_id": "school-1",
        "hub": "elimu",
        "plan_code": "elimu_standard_annual",
        "status": "active",
        "starts_at": now - timedelta(days=1),
        "ends_at": now + timedelta(days=364),
    }


def test_elimu_entitlement_is_inherited_from_school_subscription(monkeypatch):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    school_subscription = _school_subscription(now)
    monkeypatch.setattr(subscriptions, "now_utc", lambda: now)
    monkeypatch.setattr(subscriptions, "_active_subscription", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        subscriptions,
        "_active_owned_subscription",
        lambda owner_type, owner_id, hub, current: school_subscription
        if (owner_type, owner_id, hub) == ("school", "school-1", "elimu")
        else None,
    )
    monkeypatch.setattr(permissions, "find_school_for_user", lambda user_id: "school-1")
    monkeypatch.setattr(
        subscriptions,
        "collection",
        lambda name: Mock(find_one=lambda query: None),
    )

    result = subscriptions.resolve_entitlement("teacher-1", "elimu", "advanced_reports")

    assert result["allowed"] is True
    assert result["paid_subscription"] is True
    assert result["subscription"]["owner_type"] == "school"
    assert result["subscription"]["owner_id"] == "school-1"


def test_personal_elimu_subscription_cannot_replace_missing_school_subscription(monkeypatch):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    personal_subscription = {
        "_id": "personal-subscription-1",
        "user_id": "teacher-1",
        "hub": "elimu",
        "plan_code": "elimu_advanced_annual",
        "status": "active",
        "starts_at": now - timedelta(days=1),
        "ends_at": now + timedelta(days=364),
    }
    monkeypatch.setattr(subscriptions, "now_utc", lambda: now)
    monkeypatch.setattr(
        subscriptions,
        "_active_subscription",
        lambda *args, **kwargs: personal_subscription,
    )
    monkeypatch.setattr(subscriptions, "_active_owned_subscription", lambda *args, **kwargs: None)
    monkeypatch.setattr(permissions, "find_school_for_user", lambda user_id: "school-1")
    monkeypatch.setattr(
        subscriptions,
        "collection",
        lambda name: Mock(find_one=lambda query: None),
    )

    result = subscriptions.resolve_entitlement("teacher-1", "elimu", "advanced_reports")

    assert result["allowed"] is False
    assert result["paid_subscription"] is False
    assert result["subscription"] is None
