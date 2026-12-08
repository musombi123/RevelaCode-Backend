"""Background job lifecycle, isolated from Flask/Gunicorn web workers.

This module intentionally does not import the Flask application. Render's
worker process can execute the legacy scheduled tasks without registering
HTTP routes, opening unrelated integrations, or loading web-only secrets.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime

logger = logging.getLogger("revelacode.background_jobs")

_background_jobs_started = False
_background_jobs_lock = threading.Lock()


def maybe_import_sda_q3_2026() -> None:
    """Run the optional SDA importer only when explicitly enabled."""
    enabled = os.getenv("IMPORT_SDA_Q3_2026", "false").strip().casefold()
    if enabled != "true":
        logger.info("SDA Q3 2026 importer disabled")
        return

    try:
        from backend.study.import_sda_q3_2026 import import_q3

        logger.info("Starting SDA Q3 2026 importer")
        result = import_q3()
        if not isinstance(result, dict):
            logger.warning("SDA importer returned an unexpected result type")
            return

        requested = result.get("lessons_requested", 0)
        successful = result.get("successful", 0)
        failed = result.get("failed", 0)
        logger.info(
            "SDA import finished | requested=%s successful=%s failed=%s",
            requested,
            successful,
            failed,
        )
        if failed:
            logger.warning("SDA import completed with failures")
    except Exception:
        logger.exception("SDA Q3 2026 importer failed")


def _sda_importer_thread() -> None:
    thread = threading.Thread(
        target=maybe_import_sda_q3_2026,
        name="SDA-Q3-2026-Importer",
        daemon=True,
    )
    thread.start()
    logger.info("SDA importer thread started")


def _daily_runner_loop() -> None:
    """Run the existing daily pipeline once per day and retry failed runs."""
    last_successful_run_date = None
    logger.info("Daily runner scheduler started")

    while True:
        today = datetime.now().date()
        if last_successful_run_date != today:
            try:
                from backend.daily_runner import run_pipeline

                logger.info("Starting daily news pipeline")
                succeeded = bool(run_pipeline())
                if succeeded:
                    last_successful_run_date = today
                    logger.info("Daily news pipeline completed successfully")
                else:
                    logger.error(
                        "Daily news pipeline returned failure; it will be retried"
                    )
            except Exception:
                logger.exception("Daily news pipeline failed; it will be retried")

        time.sleep(3600)



def _worker_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s; using default=%s", name, default)
        value = default
    return max(minimum, min(value, maximum))


def _elimu_automation_loop() -> None:
    """Poll the durable Elimu automation queue with bounded work per cycle."""
    interval = _worker_env_int("ELIMU_AUTOMATION_POLL_SECONDS", 15, 5, 300)
    batch_size = _worker_env_int("ELIMU_AUTOMATION_BATCH_SIZE", 25, 1, 50)
    logger.info(
        "Elimu automation dispatcher started | interval=%ss batch=%s",
        interval,
        batch_size,
    )
    while True:
        enabled = os.getenv("ELIMU_AUTOMATION_WORKER_ENABLED", "true").strip().casefold()
        if enabled == "true":
            try:
                from backend.jumuiya.elimu.automation.worker import run_worker_cycle

                result = run_worker_cycle(batch_size=batch_size)
                if result.get("claimed"):
                    logger.info(
                        "Elimu automation cycle | examined=%s claimed=%s",
                        result.get("examined"),
                        result.get("claimed"),
                    )
            except Exception:
                logger.exception("Elimu automation dispatcher cycle failed")
        time.sleep(interval)



def _elimu_fee_monitoring_loop() -> None:
    """Create daily overdue-fee review drafts; never dispatch parent messages."""
    interval = max(900, int(os.getenv("ELIMU_FEE_MONITOR_INTERVAL_SECONDS", "21600")))
    logger.info("Elimu fee monitoring started | interval=%ss", interval)
    while True:
        enabled = os.getenv("ELIMU_FEE_MONITOR_ENABLED", "true").strip().casefold()
        if enabled == "true":
            try:
                from backend.jumuiya.elimu.fee_monitoring import run_fee_monitoring_cycle

                result = run_fee_monitoring_cycle()
                if result.get("drafts_created"):
                    logger.info(
                        "Elimu fee monitoring | schools=%s students=%s drafts=%s",
                        result.get("schools_examined"),
                        result.get("students_examined"),
                        result.get("drafts_created"),
                    )
            except Exception:
                logger.exception("Elimu fee monitoring cycle failed")
        time.sleep(interval)


def start_background_jobs() -> None:
    """Start the legacy job loops once in this worker process."""
    global _background_jobs_started

    with _background_jobs_lock:
        if _background_jobs_started:
            logger.info("Background jobs already started in this process")
            return
        _background_jobs_started = True

    _sda_importer_thread()
    automation_thread = threading.Thread(
        target=_elimu_automation_loop,
        name="Elimu-Automation-Worker",
        daemon=True,
    )
    automation_thread.start()
    logger.info("Elimu automation worker thread started")
    fee_monitor_thread = threading.Thread(
        target=_elimu_fee_monitoring_loop,
        name="Elimu-Fee-Monitor",
        daemon=True,
    )
    fee_monitor_thread.start()
    logger.info("Elimu fee monitoring thread started")
    thread = threading.Thread(
        target=_daily_runner_loop,
        name="Daily-Runner",
        daemon=True,
    )
    thread.start()
    logger.info("Daily runner thread started")
