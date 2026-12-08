from backend.jumuiya.elimu.automation import jobs
from backend.jumuiya.elimu.automation.constants import (
    JOB_CANCELLED,
    JOB_FAILED,
    JOB_PENDING,
    JOB_RETRYING,
    JOB_RUNNING,
    JOB_SUCCEEDED,
)


def test_job_status_constants_are_the_single_lifecycle_contract():
    assert jobs.JOB_PENDING == JOB_PENDING == "pending"
    assert jobs.JOB_RUNNING == JOB_RUNNING == "running"
    assert jobs.JOB_RETRYING == JOB_RETRYING == "retrying"
    assert jobs.JOB_SUCCEEDED == JOB_SUCCEEDED == "succeeded"
    assert jobs.JOB_FAILED == JOB_FAILED == "failed"
    assert jobs.JOB_CANCELLED == JOB_CANCELLED == "cancelled"


def test_empty_trigger_context_never_matches_enabled_rules():
    assert not jobs.trigger_matches(
        {"trigger": "attendance.recorded"},
        {},
    )
    assert not jobs.trigger_matches(
        {"trigger": "daily"},
        None,
    )


def test_trigger_matching_supports_exact_and_wildcard_events():
    assert jobs.trigger_matches(
        {"trigger": "attendance.recorded"},
        {"trigger": "attendance.recorded"},
    )
    assert jobs.trigger_matches(
        {"trigger": "attendance.*"},
        {"event": "attendance.recorded"},
    )
    assert not jobs.trigger_matches(
        {"trigger": "attendance.*"},
        {"event": "fees.overdue"},
    )


def test_idempotency_uses_source_event_id_when_available():
    rule = {"_id": "rule-1", "trigger": "attendance.recorded"}
    first = jobs.build_idempotency_key(
        "school-1",
        rule,
        {"event_id": "event-123"},
    )
    second = jobs.build_idempotency_key(
        "school-1",
        rule,
        {"event_id": "event-123"},
    )
    assert first == second
    assert "event:event-123" in first


def test_idempotency_does_not_suppress_distinct_manual_invocations():
    rule = {"_id": "rule-1", "trigger": "daily"}
    first = jobs.build_idempotency_key("school-1", rule, {"trigger": "daily"})
    second = jobs.build_idempotency_key("school-1", rule, {"trigger": "daily"})
    assert first != second
