from unittest.mock import patch

import pytest

from backend.jumuiya.elimu.automation import worker


def test_unimplemented_action_fails_closed():
    job = {
        "_id": "job-1",
        "school_id": "school-1",
        "rule_id": "rule-1",
        "action": "send_reminder",
        "payload": {},
    }
    rule = {"_id": "rule-1", "school_id": "school-1", "enabled": True, "created_by": "owner-1", "action": "send_reminder"}

    with patch.object(worker, "_rule_for_job", return_value=rule), \
         patch.object(worker, "authorize") as authorize:
        with pytest.raises(ValueError, match="no verified worker implementation"):
            worker._execute_claimed_job(job)

    authorize.assert_called_once_with("owner-1", "automation.manage", "school-1")


def test_create_alert_requires_real_message_and_active_school_recipients():
    job = {"_id": "job-2", "school_id": "school-1"}
    payload = {"title": "Fee deadline", "message": "Fees are due Friday", "severity": "warning"}

    members = [
        {"user_id": "principal-1"},
        {"user_id": "owner-1"},
        {"user_id": "principal-1"},
    ]
    with patch.object(worker, "collection") as collection, \
         patch.object(worker, "notify", side_effect=lambda uid, data: {"id": uid}) as notify:
        collection.return_value.find.return_value.limit.return_value = members
        result = worker._execute_create_alert(job, payload)

    assert result["status"] == "completed"
    assert result["recipient_count"] == 2
    assert result["recipient_user_ids"] == ["principal-1", "owner-1"]
    assert notify.call_count == 2


def test_create_alert_rejects_empty_message():
    with pytest.raises(ValueError, match="both title and message"):
        worker._execute_create_alert(
            {"_id": "job-3", "school_id": "school-1"},
            {"title": "Missing message", "message": ""},
        )


def test_create_alert_rejects_unapproved_recipient_role():
    with pytest.raises(ValueError, match="unsupported role"):
        worker._alert_recipients("school-1", {"recipient_roles": ["teacher"]})



def test_job_cannot_change_action_after_rule_creation():
    job = {
        "_id": "job-4",
        "school_id": "school-1",
        "rule_id": "rule-4",
        "action": "create_alert",
        "payload": {},
    }
    rule = {
        "_id": "rule-4",
        "school_id": "school-1",
        "enabled": True,
        "created_by": "owner-1",
        "action": "send_reminder",
    }

    with patch.object(worker, "_rule_for_job", return_value=rule), \\
         patch.object(worker, "authorize"):
        with pytest.raises(ValueError, match="does not match its source rule"):
            worker._execute_claimed_job(job)
