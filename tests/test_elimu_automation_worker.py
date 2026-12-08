from backend.jumuiya.elimu.automation import services, worker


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
    seen = []

    class ActiveMemberCollection:
        def __init__(self, name):
            self.name = name

        def find_one(self, query):
            if self.name == "jumuiya_notifications":
                return None
            assert query["school_id"] == "school-1"
            assert query["status"] == "active"
            return {"user_id": query["user_id"], "school_id": "school-1"}

    monkeypatch.setattr(worker, "collection", lambda name: ActiveMemberCollection(name))
    monkeypatch.setattr(
        worker,
        "notify",
        lambda user_id, data: seen.append((user_id, data)) or {"id": "notice-1"},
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
    assert [item[0] for item in seen] == ["user-1", "user-2"]
    assert all(item[1]["data"]["school_id"] == "school-1" for item in seen)


def test_create_alert_rejects_non_member_recipient(monkeypatch):
    class MissingMemberCollection:
        def find_one(self, query):
            return None

    monkeypatch.setattr(worker, "collection", lambda _name: MissingMemberCollection())
    monkeypatch.setattr(
        worker,
        "notify",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not notify")),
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
