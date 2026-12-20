from datetime import date, datetime, timezone

from bson import BSON

from backend.jumuiya.elimu.sync.bulk_import import _as_utc_datetime, _sanitize_record


def test_sanitize_record_converts_excel_date_values_to_iso_dates():
    record = {
        "date_of_birth": date(2012, 4, 15),
        "profile": {"enrolment": {"admitted_on": date(2020, 1, 6)}},
        "history": [{"effective_date": date(2024, 9, 1)}],
    }

    normalized = _sanitize_record(record)

    assert normalized["date_of_birth"] == "2012-04-15"
    assert normalized["profile"]["enrolment"]["admitted_on"] == "2020-01-06"
    assert normalized["history"][0]["effective_date"] == "2024-09-01"
    BSON.encode(normalized)


def test_sanitize_record_preserves_bson_supported_datetimes():
    timestamp = datetime(2024, 9, 1, 12, 30, tzinfo=timezone.utc)

    normalized = _sanitize_record({"recorded_at": timestamp})

    assert normalized["recorded_at"] == timestamp
    BSON.encode(normalized)


def test_sanitize_record_converts_dates_inside_tuples_to_bson_safe_lists():
    normalized = _sanitize_record({"dates": (date(2020, 1, 1), date(2020, 1, 2))})

    assert normalized["dates"] == ["2020-01-01", "2020-01-02"]
    BSON.encode(normalized)


def test_as_utc_datetime_treats_naive_mongodb_datetime_as_utc():
    stored = datetime(2026, 12, 20, 18, 6)

    normalized = _as_utc_datetime(stored)

    assert normalized == datetime(2026, 12, 20, 18, 6, tzinfo=timezone.utc)
    assert normalized.tzinfo is timezone.utc


def test_as_utc_datetime_converts_aware_datetime_to_utc():
    from datetime import timedelta

    stored = datetime.fromisoformat("2026-12-20T21:06:00+03:00")

    assert _as_utc_datetime(stored) == datetime(2026, 12, 20, 18, 6, tzinfo=timezone.utc)


def test_as_utc_datetime_ignores_non_datetime_values():
    assert _as_utc_datetime(None) is None
    assert _as_utc_datetime("2026-12-20T18:06:00Z") is None
