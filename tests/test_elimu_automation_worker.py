from types import SimpleNamespace

from backend.jumuiya.elimu.automation import jobs, services, worker


class FakeCollection:
    def __init__(self, document=None):
        self.document = document

    def find_one(self, query):
        return self.document


def test_unimplemented_registered_action_is_held_for_review(monkeypatch):
    rule = {
        "_id": "rule-1",
        "school_id": "school-1",
        "enabled": True,
        "action": "create_report",
        "created_by": "user-1",
        "configuration": {},
    }
    monkeypatch.setattr(worker, "collection", lambda _name: FakeCollection(rule))
    monkeypatch.setattr(
        worker,
        "authorize",
        lambda user_id, permission, school_id=None: {
            "user_id": user_id,
            "school_id": school_id,
            "permissions": [permission],
            "role": "owner",
        },
    )
    captured = {}
    monkeypatch.setattr(services, "write_log", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        worker.jobs,
        "mark_needs_review",
        lambda school_id, job_id, reason, token, result=None: captured.update({
            "school_id": school_id,
            "job_id": job_id,
            "reason": reason,
            "token": token,
        }) or {"status": "needs_review"},
    )
    monkeypatch.setattr(
        worker.jobs,
        "complete_job",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not succeed")),
    )

    result = worker.execute_claimed_job({
        "_id": "job-1",
        "school_id": "school-1",
        "rule_id": "rule-1",
        "action": "create_report",
        "payload": {},
        "worker_token": "lease-1",
    })

    assert result["status"] == "needs_review"
    assert captured["school_id"] == "school-1"
    assert captured["job_id"] == "job-1"
    assert captured["token"] == "lease-1"
    assert "no completed Elimu domain-service implementation" in captured["reason"]


def test_create_alert_persists_only_to_active_school_members(monkeypatch):
    persisted = []

    class ActiveMemberCollection:
        def find_one(self, query):
            assert query["school_id"] == "school-1"
            assert query["status"] == "active"
            return {"user_id": query["user_id"], "school_id": "school-1"}

    monkeypatch.setattr(worker, "collection", lambda _name: ActiveMemberCollection())
    monkeypatch.setattr(
        worker,
        "_persist_alert_once",
        lambda user_id, school_id, job_id, title, message, severity:
            persisted.append((user_id, school_id, job_id, title, message, severity)) or True,
    )

    result = worker._execute_create_alert(
        "school-1",
        "user-1",
        {
            "title": "Attendance review",
            "message": "Please review today's attendance exceptions.",
            "severity": "warning",
            "recipients": ["user-1", "user-2"],
        },
        "job-1",
    )

    assert result["status"] == "succeeded"
    assert result["recipient_count"] == 2
    assert [item[0] for item in persisted] == ["user-1", "user-2"]
    assert all(item[1:3] == ("school-1", "job-1") for item in persisted)


def test_create_alert_rejects_non_member_recipient(monkeypatch):
    class MissingMemberCollection:
        def find_one(self, query):
            return None

    monkeypatch.setattr(worker, "collection", lambda _name: MissingMemberCollection())
    monkeypatch.setattr(
        worker,
        "_persist_alert_once",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not persist")),
    )

    try:
        worker._execute_create_alert(
            "school-1",
            "user-1",
            {
                "title": "Alert",
                "message": "Restricted",
                "recipients": ["outsider"],
            },
            "job-2",
        )
    except PermissionError as error:
        assert "not an active member" in str(error)
    else:
        raise AssertionError("Expected non-member recipient to be rejected")


def test_alert_notification_id_is_stable_for_job_and_recipient(monkeypatch):
    calls = []

    class NotificationCollection:
        def update_one(self, query, update, upsert=False):
            calls.append((query, update, upsert))
            return SimpleNamespace(upserted_id=query["_id"], matched_count=0)

    monkeypatch.setattr(worker, "collection", lambda _name: NotificationCollection())
    assert worker._persist_alert_once("user-1", "school-1", "job-1", "Title", "Message", "info")
    assert worker._persist_alert_once("user-1", "school-1", "job-1", "Title", "Message", "info")

    assert calls[0][0]["_id"] == calls[1][0]["_id"]
    assert calls[0][2] is True
    assert calls[0][1]["$setOnInsert"]["data"]["automation_job_id"] == "job-1"


def test_recover_all_stale_jobs_clears_worker_token(monkeypatch):
    captured = {}

    class JobsCollection:
        def update_many(self, query, update):
            captured["query"] = query
            captured["update"] = update
            return SimpleNamespace(modified_count=2)

    monkeypatch.setattr(jobs, "collection", lambda _name: JobsCollection())
    result = jobs.recover_all_stale_jobs()

    assert result["recovered"] == 2
    assert captured["query"]["status"] == jobs.JOB_RUNNING
    assert captured["update"]["$set"]["status"] == jobs.JOB_RETRYING
    assert "_worker_token" in captured["update"]["$unset"]
