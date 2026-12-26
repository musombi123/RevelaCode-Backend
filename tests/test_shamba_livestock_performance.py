from datetime import datetime, timedelta, timezone

from backend.jumuiya.shamba.operations import _veterinary_due_status


def test_veterinary_due_status_marks_past_due_as_overdue():
    now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    assert _veterinary_due_status(now - timedelta(seconds=1), now) == "overdue"


def test_veterinary_due_status_marks_next_seven_days_due_soon():
    now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    assert _veterinary_due_status(now + timedelta(days=7), now) == "due_soon"


def test_veterinary_due_status_marks_later_follow_up_scheduled():
    now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    assert _veterinary_due_status(now + timedelta(days=8), now) == "scheduled"


def test_veterinary_due_status_accepts_iso_dates_and_normalises_naive_values():
    now = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
    assert _veterinary_due_status("2026-12-27T12:00:00Z", now) == "due_soon"
    assert _veterinary_due_status(datetime(2026, 12, 27, 12), now) == "due_soon"


def test_veterinary_due_status_ignores_invalid_or_missing_dates():
    assert _veterinary_due_status(None) is None
    assert _veterinary_due_status("not-a-date") is None
