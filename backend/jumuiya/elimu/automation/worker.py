"""Bounded, tenant-scoped Elimu automation dispatcher.

Only actions with a verified domain effect are completed. Registered request
handlers remain in needs_review until their real domain integrations exist.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from hashlib import sha256

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.elimu.permissions import MEMBERS, authorize
from backend.jumuiya.notifications.models import notification_document

from . import jobs
from .constants import JOBS, RULES

logger = logging.getLogger("revelacode.elimu.automation.worker")

MAX_BATCH_SIZE = 50
ALERT_SEVERITIES = {"info", "warning", "critical"}
REVELAAI_ACTIONS = {"notify", "send_reminder", "request_ai_analysis"}


def _object_id(value):
    try:
        return ObjectId(str(value))
    except Exception:
        return value


def _now():
    return datetime.now(timezone.utc)


def _review(school_id, job_id, token, reason, *, rule_id=None, action=None):
    updated = jobs.mark_needs_review(
        school_id,
        job_id,
        reason,
        token,
        result={"requires_human_review": True},
    )
    if updated:
        from .services import write_log
        write_log(
            school_id,
            rule_id=rule_id,
            job_id=job_id,
            event="job.needs_review",
            status="needs_review",
            error=reason,
            result={"action": action},
        )
    return updated


def _persist_alert_once(user_id, school_id, job_id, title, message, severity):
    """Atomically upsert one notification per automation job and recipient."""
    stable_key = sha256(
        f"{school_id}:{job_id}:{user_id}".encode("utf-8")
    ).hexdigest()
    notification_id = ObjectId(stable_key[:24])
    document = notification_document(user_id, {
        "title": title,
        "message": message,
        "type": severity,
        "data": {
            "source": "elimu_automation",
            "school_id": str(school_id),
            "automation_job_id": str(job_id),
            "idempotency_key": stable_key,
        },
    })
    document["_id"] = notification_id
    try:
        result = collection("jumuiya_notifications").update_one(
            {"_id": notification_id, "user_id": str(user_id)},
            {"$setOnInsert": document},
            upsert=True,
        )
        return bool(
            getattr(result, "upserted_id", None)
            or getattr(result, "matched_count", 0)
        )
    except DuplicateKeyError:
        # Concurrent upserts can race on Mongo's unique _id index. The
        # winner's persisted record is the idempotent success for this job.
        existing = collection("jumuiya_notifications").find_one({
            "_id": notification_id,
            "user_id": str(user_id),
        })
        if existing:
            return True
        raise


def _execute_create_alert(school_id, actor_id, payload, job_id):
    """Persist idempotent in-app alerts only for active members of this school."""
    title = str(payload.get("title") or "").strip()[:160]
    message = str(payload.get("message") or "").strip()[:2000]
    severity = str(payload.get("severity") or "info").strip().lower()
    if not title or not message:
        raise ValueError("create_alert requires both title and message.")
    if severity not in ALERT_SEVERITIES:
        raise ValueError("create_alert severity must be info, warning, or critical.")

    recipients = payload.get("recipients")
    if recipients is None:
        recipients = [actor_id]
    if not isinstance(recipients, list) or not recipients or len(recipients) > 50:
        raise ValueError("create_alert recipients must contain 1 to 50 school members.")

    recipients = list(dict.fromkeys(str(value or "").strip() for value in recipients))
    if any(not value for value in recipients):
        raise ValueError("create_alert recipients cannot contain empty user IDs.")

    # Validate the entire recipient set before creating any notifications.
    for user_id in recipients:
        membership = collection(MEMBERS).find_one({
            "school_id": str(school_id),
            "user_id": user_id,
            "status": "active",
        })
        if not membership:
            raise PermissionError("An alert recipient is not an active member of this school.")

    delivered = []
    for user_id in recipients:
        if not _persist_alert_once(
            user_id, school_id, job_id, title, message, severity
        ):
            raise RuntimeError("The school alert could not be persisted.")
        delivered.append(user_id)

    return {
        "status": "succeeded",
        "action": "create_alert",
        "recipient_count": len(delivered),
        "recipients": delivered,
        "title": title,
    }

def execute_claimed_job(claimed_job):
    """Execute one claimed job and enforce a fenced terminal transition."""
    school_id = str(claimed_job.get("school_id") or "")
    job_id = str(claimed_job.get("_id") or "")
    token = str(claimed_job.get("worker_token") or "")
    rule_id = str(claimed_job.get("rule_id") or "")
    if not all((school_id, job_id, token, rule_id)):
        logger.error("Claimed Elimu job is missing tenant, identity, or lease data")
        return {"status": "invalid_claim"}

    rule = collection(RULES).find_one({
        "school_id": school_id,
        "_id": _object_id(rule_id),
    })
    if not rule or rule.get("enabled") is not True:
        return _review(
            school_id, job_id, token,
            "The source rule was deleted or disabled before execution.",
            rule_id=rule_id, action=claimed_job.get("action"),
        )

    action = str(claimed_job.get("action") or "").strip().lower()
    if action != str(rule.get("action") or "").strip().lower():
        return _review(
            school_id, job_id, token,
            "The rule action changed after this job was queued.",
            rule_id=rule_id, action=action,
        )

    if action in REVELAAI_ACTIONS:
        return _review(
            school_id, job_id, token,
            "This action depends on the separate RevelaAI/message-preparation flow and is not executable by the Elimu worker.",
            rule_id=rule_id, action=action,
        )

    try:
        from .actions import get_action
        definition = get_action(action)
        actor_id = str(rule.get("created_by") or "")
        if not actor_id:
            raise PermissionError("The automation rule has no accountable creator.")
        membership = authorize(actor_id, definition.permission, school_id=school_id)
        if str(membership.get("school_id") or "") != school_id:
            raise PermissionError("The automation actor is not authorized in this school.")

        payload = dict(rule.get("configuration") or {})
        if isinstance(claimed_job.get("payload"), dict):
            payload.update(claimed_job["payload"])

        if action == "create_alert":
            result = _execute_create_alert(school_id, actor_id, payload, job_id)
        else:
            return _review(
                school_id, job_id, token,
                "The action is registered but has no completed Elimu domain-service implementation yet.",
                rule_id=rule_id, action=action,
            )

        completed = jobs.complete_job(
            school_id, job_id, result=result, worker_token=token,
        )
        if completed:
            from .services import write_log
            write_log(
                school_id,
                rule_id=rule_id,
                job_id=job_id,
                user_id=actor_id,
                event="job.completed",
                status="success",
                result=result,
            )
            return {"status": "succeeded", "job_id": job_id}
        return {"status": "lease_lost", "job_id": job_id}

    except (APIError, PermissionError, ValueError) as exc:
        return _review(
            school_id, job_id, token, str(exc),
            rule_id=rule_id, action=action,
        )
    except Exception as exc:
        logger.exception("Elimu automation job %s failed", job_id)
        failed = jobs.fail_job(
            school_id,
            job_id,
            str(exc),
            retry=True,
            worker_token=token,
        )
        if failed:
            from .services import write_log
            write_log(
                school_id,
                rule_id=rule_id,
                job_id=job_id,
                event="job.failed",
                status=failed.get("status", "failed"),
                error=exc,
            )
            return {"status": failed.get("status"), "job_id": job_id}
        return {"status": "lease_lost", "job_id": job_id}


def run_worker_cycle(batch_size=25):
    """Claim and process a bounded batch across all school tenants."""
    limit = max(1, min(int(batch_size or 25), MAX_BATCH_SIZE))
    timestamp = _now()
    recovery = jobs.recover_all_stale_jobs()
    query = {
        "$or": [
            {"status": "pending", "scheduled_at": {"$lte": timestamp}},
            {"status": "retrying", "next_retry_at": {"$lte": timestamp}},
        ]
    }
    candidates = list(
        collection(JOBS).find(query).sort(
            [("scheduled_at", 1), ("created_at", 1)]
        ).limit(limit)
    )
    outcomes = []
    for candidate in candidates:
        school_id = str(candidate.get("school_id") or "")
        job_id = str(candidate.get("_id") or "")
        if not school_id or not job_id:
            continue
        claimed = jobs.claim_job(school_id, job_id)
        if not claimed:
            continue
        outcomes.append(execute_claimed_job(claimed))
    return {
        "recovered": int(recovery.get("recovered", 0)),
        "examined": len(candidates),
        "claimed": len(outcomes),
        "outcomes": outcomes,
        "processed_at": timestamp.isoformat(),
    }
