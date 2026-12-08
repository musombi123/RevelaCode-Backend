"""Bounded, school-scoped Elimu automation queue dispatcher.

Only actions with a verified deterministic implementation are executed here.
All other registered actions fail closed instead of being reported as complete.
"""
from __future__ import annotations

import logging
import os
import time
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from typing import Any

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError
from backend.jumuiya.elimu.permissions import authorize
from backend.jumuiya.notifications.models import notification_document

from . import jobs
from .constants import JOB_PENDING, JOB_RETRYING, JOB_RUNNING, JOB_FAILED
from .services import LOGS, RULES, write_log

logger = logging.getLogger("revelacode.elimu.automation.worker")
MEMBERS = "jumuiya_elimu_school_members"
NOTIFICATIONS = "jumuiya_notifications"

# Deliberately narrow until each action has a real domain-service implementation.
EXECUTABLE_ACTIONS = frozenset({"create_alert"})
ALLOWED_ALERT_SEVERITIES = frozenset({"info", "warning", "critical"})
ALLOWED_RECIPIENT_ROLES = frozenset({"owner", "principal", "bursar", "registrar"})


def _oid(value: Any) -> Any:
    try:
        return ObjectId(str(value))
    except Exception:
        return value


def _rule_for_job(job: dict) -> dict | None:
    rule_id = job.get("rule_id")
    if not rule_id:
        return None
    return collection(RULES).find_one({
        "school_id": str(job.get("school_id")),
        "_id": _oid(rule_id),
    })


def _alert_recipients(school_id: str, payload: dict) -> list[str]:
    requested_roles = payload.get("recipient_roles")
    if requested_roles is None:
        roles = ["owner", "principal"]
    elif isinstance(requested_roles, list):
        roles = sorted({str(role).strip().lower() for role in requested_roles})
        if not roles or not set(roles).issubset(ALLOWED_RECIPIENT_ROLES):
            raise ValueError("Alert recipient_roles contains an unsupported role.")
    else:
        raise ValueError("Alert recipient_roles must be a list.")

    members = collection(MEMBERS).find({
        "school_id": str(school_id),
        "status": "active",
        "role": {"$in": roles},
    }).limit(100)
    return list(dict.fromkeys(
        str(member.get("user_id")).strip()
        for member in members
        if str(member.get("user_id") or "").strip()
    ))


def _persist_alert_notification(user_id: str, job: dict, title: str, message: str, severity: str) -> bool:
    """Persist one alert exactly once per job and recipient."""
    school_id = str(job.get("school_id") or "")
    job_id = str(job.get("_id") or "")
    stable_key = sha256(f"{school_id}:{job_id}:{user_id}".encode("utf-8")).hexdigest()
    notification_id = ObjectId(stable_key[:24])
    document = notification_document(user_id, {
        "title": title,
        "message": message,
        "type": "action_needed" if severity == "critical" else severity,
        "data": {
            "school_id": school_id,
            "source": "elimu_automation",
            "job_id": job_id,
            "severity": severity,
            "idempotency_key": stable_key,
        },
    })
    document["_id"] = notification_id
    try:
        result = collection(NOTIFICATIONS).update_one(
            {"_id": notification_id},
            {"$setOnInsert": document},
            upsert=True,
        )
        return bool(getattr(result, "upserted_id", None) or getattr(result, "matched_count", 0))
    except DuplicateKeyError:
        existing = collection(NOTIFICATIONS).find_one({
            "_id": notification_id,
            "user_id": str(user_id),
        })
        if existing:
            return True
        raise


def _execute_create_alert(job: dict, payload: dict) -> dict:
    school_id = str(job.get("school_id") or "").strip()
    title = str(payload.get("title") or "").strip()[:160]
    message = str(payload.get("message") or "").strip()[:2000]
    severity = str(payload.get("severity") or "info").strip().lower()
    if not school_id:
        raise ValueError("Automation job has no school scope.")
    if not title or not message:
        raise ValueError("create_alert requires both title and message.")
    if severity not in ALLOWED_ALERT_SEVERITIES:
        raise ValueError("Invalid alert severity.")

    recipient_ids = _alert_recipients(school_id, payload)
    if not recipient_ids:
        raise ValueError("No active school recipients are configured for this alert.")

    delivered = []
    for recipient_id in recipient_ids:
        if _persist_alert_notification(recipient_id, job, title, message, severity):
            delivered.append(recipient_id)

    if not delivered:
        raise RuntimeError("The alert could not be persisted for any recipient.")

    return {
        "status": "completed",
        "action": "create_alert",
        "school_id": school_id,
        "title": title,
        "severity": severity,
        "recipient_count": len(delivered),
        "recipient_user_ids": delivered,
    }


def _execute_claimed_job(job: dict) -> dict:
    school_id = str(job.get("school_id") or "").strip()
    rule = _rule_for_job(job)
    if not rule:
        raise ValueError("The automation rule no longer exists in this school.")

    if not rule.get("enabled", True):
        raise ValueError("The automation rule is disabled; queued work was not executed.")

    actor_id = str(rule.get("created_by") or "").strip()
    if not actor_id:
        raise PermissionError("The rule has no accountable creator; manual review is required.")

    # Re-check the rule owner's current membership and permission at execution time.
    authorize(actor_id, "automation.manage", school_id)

    job_action = str(job.get("action") or "").strip().lower()
    rule_action = str(rule.get("action") or "").strip().lower()
    if not job_action or job_action != rule_action:
        raise ValueError("The queued job action does not match its source rule.")
    action = rule_action
    if action not in EXECUTABLE_ACTIONS:
        raise ValueError(
            f"Action '{action or 'unknown'}' has no verified worker implementation yet; "
            "the job was not executed."
        )

    payload = rule.get("configuration") if isinstance(rule.get("configuration"), dict) else {}
    job_payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    payload = {**payload, **job_payload}
    if action == "create_alert":
        return _execute_create_alert(job, payload)

    raise ValueError("No executor is registered for this action.")


def run_worker_cycle(batch_size: int = 20) -> dict:
    """Recover expired leases and execute a bounded batch of due jobs."""
    limit = max(1, min(int(batch_size or 20), 100))
    now = datetime.now(timezone.utc)

    stale_schools = collection(jobs.JOBS).distinct("school_id", {"status": JOB_RUNNING})
    recovered = 0
    for school_id in stale_schools:
        if not school_id:
            continue
        result = jobs.recover_stale_jobs(str(school_id))
        recovered += int(result.get("recovered", 0))

    candidates = list(collection(jobs.JOBS).find({
        "$or": [
            {"status": JOB_PENDING, "scheduled_at": {"$lte": now}},
            {"status": JOB_RETRYING, "next_retry_at": {"$lte": now}},
        ]
    }).sort([("scheduled_at", 1), ("created_at", 1)]).limit(limit))

    counts = {"claimed": 0, "succeeded": 0, "failed": 0, "skipped": 0}
    for candidate in candidates:
        school_id = str(candidate.get("school_id") or "").strip()
        job_id = str(candidate.get("_id") or "")
        if not school_id or not job_id:
            counts["skipped"] += 1
            continue

        claimed = jobs.claim_job(school_id, job_id)
        if not claimed:
            counts["skipped"] += 1
            continue
        counts["claimed"] += 1
        claim_token = claimed.get("claim_token")

        try:
            result = _execute_claimed_job(claimed)
            if result.get("status") != "completed":
                raise ValueError("Executor did not prove a completed operation.")
            completed = jobs.complete_job(
                school_id, job_id, result=result, claim_token=claim_token
            )
            if not completed:
                raise RuntimeError("Job lease was lost before completion could be recorded.")
            write_log(
                school_id,
                rule_id=claimed.get("rule_id"),
                job_id=job_id,
                user_id=(claimed.get("payload") or {}).get("requested_by"),
                event="job.executed",
                status="success",
                context={"action": claimed.get("action")},
                result=result,
            )
            counts["succeeded"] += 1
        except Exception as exc:
            permanent = isinstance(exc, (ValueError, PermissionError, APIError))
            failed = jobs.fail_job(
                school_id,
                job_id,
                error=str(exc),
                retry=not permanent,
                claim_token=claim_token,
            )
            write_log(
                school_id,
                rule_id=claimed.get("rule_id"),
                job_id=job_id,
                user_id=(claimed.get("payload") or {}).get("requested_by"),
                event="job.execution_failed",
                status="failed",
                context={"action": claimed.get("action")},
                error=str(exc),
            )
            if failed and failed.get("status") == JOB_FAILED:
                counts["failed"] += 1
            else:
                counts["skipped"] += 1
            logger.exception("Elimu automation job execution failed: school=%s job=%s", school_id, job_id)

    return {
        "ok": True,
        "recovered": recovered,
        **counts,
        "batch_size": limit,
        "checked_at": now.isoformat(),
    }


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s value; using default=%s", name, default)
        value = default
    return max(minimum, min(value, maximum))


def run_worker_loop() -> None:
    """Poll with a bounded batch; errors never terminate the worker process."""
    interval = _bounded_env_int("ELIMU_AUTOMATION_POLL_SECONDS", 15, 5, 300)
    batch_size = _bounded_env_int("ELIMU_AUTOMATION_BATCH_SIZE", 20, 1, 100)
    logger.info("Elimu automation dispatcher started (interval=%ss batch=%s)", interval, batch_size)
    while True:
        try:
            result = run_worker_cycle(batch_size=batch_size)
            if result["claimed"] or result["recovered"]:
                logger.info("Elimu automation cycle: %s", result)
        except Exception:
            logger.exception("Elimu automation worker cycle crashed; retrying")
        time.sleep(interval)
