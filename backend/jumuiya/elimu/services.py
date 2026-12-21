# backend/jumuiya/elimu/services.py

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ReturnDocument

from backend.jumuiya.core.audit import log_action
from backend.jumuiya.core.database import collection
from backend.jumuiya.core.errors import APIError

from backend.jumuiya.elimu.models import (
    assessment_document,
    attendance_document,
    cbc_project_document,
    class_document,
    education_profile_document,
    event_document,
    fee_document,
    lesson_document,
    assignment_document,
    school_document,
    student_document,
)
from backend.jumuiya.elimu import school_verification
from backend.jumuiya.elimu.school_structure import school_setup_catalog

# =========================================================
# COLLECTIONS
# =========================================================

SCHOOLS = "jumuiya_schools"
PROFILES = "jumuiya_education_profiles"
CLASSES = "jumuiya_classes"
STUDENTS = "jumuiya_students"
LESSONS = "jumuiya_lessons"
ASSIGNMENTS = "jumuiya_assignments"
FEES = "jumuiya_fees"
CBC = "jumuiya_cbc_projects"
ATTENDANCE = "jumuiya_attendance"
ASSESSMENTS = "jumuiya_assessments"
EVENTS = "jumuiya_school_events"


# =========================================================
# ELIMU CONTRACT / STATUS CONSTANTS
# =========================================================

ELIMU_VERSION = "4.0"
REPORT_SCHEMA_VERSION = "1.0"
DEFAULT_COUNTRY = "Kenya"
DEFAULT_CURRENCY = "KES"
DEFAULT_TIMEZONE = "Africa/Nairobi"

SCHOOL_STATUSES = {"active", "suspended", "archived"}
STUDENT_STATUSES = {
    "active",
    "inactive",
    "graduated",
    "transferred",
    "suspended",
}
EVENT_STATUSES = {"scheduled", "ongoing", "completed", "cancelled"}
ATTENDANCE_STATUSES = {"present", "late", "absent", "excused"}



INTERVENTIONS = "jumuiya_elimu_interventions"
INTERVENTION_STATUSES = {"open", "in_progress", "completed", "cancelled"}


def list_learner_interventions(user_id, *, student_id=None, status=None, limit=100):
    school = _school_document(user_id)
    query = {"school_id": str(school["_id"])}
    if student_id:
        try:
            query["student_id"] = ObjectId(str(student_id))
        except (InvalidId, TypeError):
            raise APIError("A valid student ID is required.", 422, "invalid_student_id")
    if status:
        if status not in INTERVENTION_STATUSES:
            raise APIError("Invalid intervention status.", 422, "invalid_status")
        query["status"] = status
    rows = list(collection(INTERVENTIONS).find(query).sort("created_at", -1).limit(min(200, max(1, int(limit)))))
    return {"items": [_ser(row) for row in rows], "count": len(rows)}


def create_learner_intervention(user_id, data):
    school = _school_document(user_id)
    school_id = str(school["_id"])
    student_value = str(data.get("student_id") or "").strip()
    try:
        student_id = ObjectId(student_value)
    except (InvalidId, TypeError):
        raise APIError("Select a valid learner record.", 422, "invalid_student_id")
    student = collection(STUDENTS).find_one({"_id": student_id, "school_id": school_id})
    if not student:
        raise APIError("The learner was not found in the active school.", 404, "student_not_found")

    title = str(data.get("title") or "").strip()
    objective = str(data.get("objective") or "").strip()
    if not title or len(title) > 160:
        raise APIError("Intervention title is required and must be 160 characters or fewer.", 422, "invalid_title")
    if not objective or len(objective) > 2000:
        raise APIError("A clear intervention objective is required (maximum 2,000 characters).", 422, "invalid_objective")
    due_date = str(data.get("due_date") or "").strip()
    if due_date:
        try:
            datetime.strptime(due_date, "%Y-%m-%d")
        except ValueError:
            raise APIError("Follow-up date must use YYYY-MM-DD.", 422, "invalid_due_date")

    subject = str(data.get("subject") or "").strip()[:120]
    intervention = {
        "school_id": school_id,
        "student_id": student_id,
        "student_name": student.get("full_name") or student.get("student_name") or "",
        "admission_number": student.get("admission_number") or "",
        "class_name": student.get("class_name") or "",
        "title": title,
        "subject": subject,
        "objective": objective,
        "action_plan": str(data.get("action_plan") or "").strip()[:4000],
        "baseline_mean": data.get("baseline_mean"),
        "target_mean": data.get("target_mean"),
        "due_date": due_date or None,
        "status": "open",
        "created_by": str(user_id),
        "created_at": now_utc(),
        "updated_at": now_utc(),
        "follow_up_notes": [],
    }
    result = collection(INTERVENTIONS).insert_one(intervention)
    intervention["_id"] = result.inserted_id
    log_action(user_id, "elimu.learner_intervention.created", {
        "school_id": school_id, "intervention_id": str(result.inserted_id),
        "student_id": student_value, "status": "open",
    })
    return _ser(intervention)


def update_learner_intervention(user_id, intervention_id, data):
    school = _school_document(user_id)
    try:
        object_id = ObjectId(str(intervention_id))
    except (InvalidId, TypeError):
        raise APIError("A valid intervention ID is required.", 422, "invalid_intervention_id")
    current = collection(INTERVENTIONS).find_one({"_id": object_id, "school_id": str(school["_id"])})
    if not current:
        raise APIError("Intervention not found in the active school.", 404, "intervention_not_found")

    updates = {}
    if "status" in data:
        status = str(data.get("status") or "").strip()
        if status not in INTERVENTION_STATUSES:
            raise APIError("Invalid intervention status.", 422, "invalid_status")
        updates["status"] = status
    if "follow_up_note" in data:
        note = str(data.get("follow_up_note") or "").strip()
        if not note or len(note) > 2000:
            raise APIError("Follow-up note is required and must be 2,000 characters or fewer.", 422, "invalid_follow_up_note")
        updates["follow_up_notes"] = list(current.get("follow_up_notes") or []) + [{
            "note": note, "recorded_by": str(user_id), "recorded_at": now_utc(),
        }]
    if not updates:
        raise APIError("Provide a status change or follow-up note.", 422, "empty_update")
    updates["updated_at"] = now_utc()
    collection(INTERVENTIONS).update_one({"_id": object_id, "school_id": str(school["_id"])}, {"$set": updates})
    log_action(user_id, "elimu.learner_intervention.updated", {
        "school_id": str(school["_id"]), "intervention_id": str(object_id),
        "changed_fields": sorted(key for key in updates if key != "updated_at"),
    })
    return _ser(collection(INTERVENTIONS).find_one({"_id": object_id, "school_id": str(school["_id"])}))


# =========================================================
# TIME
# =========================================================

def now_utc():
    return datetime.now(timezone.utc)


# =========================================================
# SERIALIZATION
# =========================================================

def _ser_value(value):
    if isinstance(
        value,
        ObjectId,
    ):
        return str(value)

    if isinstance(
        value,
        datetime,
    ):
        return value.isoformat()

    if isinstance(
        value,
        dict,
    ):
        return {
            str(key): _ser_value(item)
            for key, item in value.items()
        }

    if isinstance(
        value,
        list,
    ):
        return [
            _ser_value(item)
            for item in value
        ]

    return value


def _ser(doc):
    if not doc:
        return None

    output = dict(doc)

    if "_id" in output:
        output["id"] = str(
            output.pop("_id")
        )

    return _ser_value(
        output
    )


def _many(docs):
    return [
        _ser(doc)
        for doc in docs
    ]


# =========================================================
# IDS
# =========================================================

def _oid(value):
    try:
        return ObjectId(
            str(value)
        )
    except (
        InvalidId,
        TypeError,
        ValueError,
    ):
        raise APIError(
            "Invalid resource ID.",
            400,
            "invalid_id",
        )


# =========================================================
# NORMALIZATION / SAFETY HELPERS
# =========================================================

def _text(value, default=""):
    if value is None:
        return default
    return str(value).strip()


def _lower(value, default=""):
    value = _text(value, default)
    return value.lower() if value else default


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _school_id(school):
    return str(school["_id"])


def _normalize_school_payload(data):
    """Create a safe, additive school update contract."""
    payload = dict(data or {})
    payload.pop("_id", None)
    payload.pop("owner_user_id", None)

    payload.setdefault("country", DEFAULT_COUNTRY)
    payload.setdefault("currency", DEFAULT_CURRENCY)
    payload.setdefault("timezone", DEFAULT_TIMEZONE)
    payload.setdefault("schema_version", ELIMU_VERSION)

    branding = payload.get("report_branding")
    if not isinstance(branding, dict):
        branding = {}

    payload["report_branding"] = {
        "logo_url": branding.get("logo_url", payload.get("logo_url", "")),
        "primary_color": branding.get("primary_color", ""),
        "secondary_color": branding.get("secondary_color", ""),
        "footer_text": branding.get("footer_text", ""),
        "watermark": branding.get("watermark", ""),
        **branding,
    }

    settings = payload.get("settings")
    if not isinstance(settings, dict):
        settings = {}

    payload["settings"] = {
        "allow_parent_access": settings.get("allow_parent_access", False),
        "enable_notifications": settings.get("enable_notifications", True),
        "enable_print_center": settings.get("enable_print_center", True),
        "default_report_paper": settings.get("default_report_paper", "A4"),
        "default_report_orientation": settings.get(
            "default_report_orientation",
            "portrait",
        ),
        **settings,
    }

    return payload


def _normalize_event_payload(data):
    """Normalize event metadata while remaining compatible with old records."""
    payload = dict(data or {})
    annual = _safe_bool(payload.get("is_annual"), False)

    recurrence = payload.get("recurrence")
    if not isinstance(recurrence, dict):
        recurrence = {
            "type": "annual" if annual else "none"
        }
    else:
        recurrence = {
            "type": _lower(
                recurrence.get(
                    "type",
                    "annual" if annual else "none",
                ),
                "annual" if annual else "none",
            ),
            **recurrence,
        }

    payload["is_annual"] = annual
    payload["recurrence"] = recurrence
    payload.setdefault("visibility", "school")
    payload.setdefault("all_day", False)
    payload.setdefault("reminder_minutes", 0)
    payload.setdefault(
        "calendar_year",
        _text(payload.get("academic_year")),
    )
    payload.setdefault("schema_version", ELIMU_VERSION)

    return payload






def _next_events(school_id, limit=5):
    today = now_utc().date().isoformat()

    docs = (
        collection(EVENTS)
        .find(
            {
                "school_id": str(school_id),
                "status": {"$ne": "cancelled"},
                "start_date": {"$gte": today},
            }
        )
        .sort("start_date", 1)
        .limit(limit)
    )

    return _many(docs)


# =========================================================
# SCHOOL ACCOUNT
# =========================================================

def my_school(
    user_id,
):
    return _ser(
        collection(
            SCHOOLS
        ).find_one(
            {
                "owner_user_id": str(
                    user_id
                ),
                "status": "active",
            }
        )
    )


def _school_document(
    user_id,
):
    school = collection(
        SCHOOLS
    ).find_one(
        {
            "owner_user_id": str(
                user_id
            ),
            "status": "active",
        }
    )

    if not school:
        raise APIError(
            "A school account is required to access the Elimu hub.",
            403,
            "school_required",
        )

    return school


def require_school(
    user_id,
):
    """
    Hard Elimu access boundary.

    The user must own an active school account.
    """

    school = _school_document(
        user_id
    )

    return _ser(
        school
    )


def access(
    user_id,
):
    school = collection(
        SCHOOLS
    ).find_one(
        {
            "owner_user_id": str(
                user_id
            ),
            "status": "active",
        }
    )

    if school:

        return {
            "allowed": True,
            "has_school": True,
            "school": _ser(
                school
            ),
            "redirect": None,
        }

    return {
        "allowed": False,
        "has_school": False,
        "school": None,
        "reason": "school_required",
        "redirect": {
            "screen": "elimu-school-setup",
            "mode": "create",
        },
    }


# =========================================================
# SCHOOL ACCOUNT / REGISTRATION SECURITY BOUNDARY
# =========================================================

def my_school(user_id):
    """
    Return the owner's school record or pending application.

    A record being returned here does not grant dashboard access.
    """
    return school_verification.get_my_application(user_id)


def _school_document(user_id):
    """
    Internal boundary used by all protected Elimu services.

    Only approved schools, or demos explicitly enabled in development,
    may reach the operational school-management services.
    """
    return school_verification.require_accessible_school(user_id)


def require_school(user_id):
    return _ser(
        _school_document(user_id)
    )


def access(user_id):
    return school_verification.access_status(user_id)


def save_school(user_id, data):
    """
    Backwards-compatible function name.

    It now submits an application instead of immediately activating
    a new school.
    """
    return school_verification.submit_application(
        user_id,
        data,
    )


# =========================================================
# EDUCATION PROFILE
# =========================================================

def get_profile(
    user_id,
):
    _school_document(
        user_id
    )

    doc = collection(
        PROFILES
    ).find_one(
        {
            "user_id": str(
                user_id
            )
        }
    )

    return _ser(
        doc
    )


def save_profile(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )

    uid = str(
        user_id
    )

    now = now_utc()

    update = {
        **data,
        "user_id": uid,
        "school_id": str(
            school["_id"]
        ),
        "updated_at": now,
        "status": "active",
    }

    doc = collection(
        PROFILES
    ).find_one_and_update(
        {
            "user_id": uid
        },
        {
            "$set": update,
            "$setOnInsert": {
                "created_at": now
            },
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )

    log_action(
        uid,
        "elimu.profile.updated",
        "education_profile",
        doc["_id"],
    )

    return _ser(
        doc
    )


# =========================================================
# CLASSES
# =========================================================

def create_class(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )
    setup_status = require_school_academic_setup(user_id)
    setup = setup_status.get("academic_setup") or {}
    levels = setup.get("levels") or []
    streams_by_level = setup.get("streams_by_level") or {}
    requested_level = str(data.get("level") or data.get("name") or "").strip()
    requested_stream = str(data.get("stream") or "").strip()
    configured_level = next(
        (level for level in levels if str(level).casefold() == requested_level.casefold()),
        None,
    )
    if not configured_level or not requested_stream:
        raise APIError(
            "Choose a configured class level and stream from School establishment.",
            422,
            "class_outside_academic_structure",
        )
    configured_stream = next(
        (
            stream
            for stream in streams_by_level.get(configured_level, [])
            if str(stream).casefold() == requested_stream.casefold()
        ),
        None,
    )
    if not configured_stream:
        raise APIError(
            "This stream is not configured for the selected class level. Update School establishment first.",
            422,
            "class_outside_academic_structure",
        )
    data = {**data, "name": configured_level, "level": configured_level, "stream": configured_stream}

    document = class_document(
        school["_id"],
        data,
    )

    result = collection(
        CLASSES
    ).insert_one(
        document
    )

    document["_id"] = (
        result.inserted_id
    )

    log_action(
        user_id,
        "elimu.class.created",
        "class",
        result.inserted_id,
        {
            "school_id": str(
                school["_id"]
            )
        },
    )

    return _ser(
        document
    )


def list_classes(
    user_id,
):
    school = _school_document(
        user_id
    )

    docs = (
        collection(CLASSES)
        .find(
            {
                "school_id": str(
                    school["_id"]
                ),
                "status": "active",
            }
        )
        .sort(
            [
                ("level", 1),
                ("name", 1),
            ]
        )
    )

    return _many(
        docs
    )


# =========================================================
# STUDENTS
# =========================================================

def create_student(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )
    require_school_academic_setup(user_id)

    admission_number = str(
        data["admission_number"]
    ).strip()

    duplicate = collection(
        STUDENTS
    ).find_one(
        {
            "school_id": str(
                school["_id"]
            ),
            "admission_number": admission_number,
        }
    )

    if duplicate:
        raise APIError(
            "A student with this admission number already exists.",
            409,
            "student_exists",
        )

    class_id = data.get(
        "class_id"
    )

    if class_id:

        class_doc = collection(
            CLASSES
        ).find_one(
            {
                "_id": _oid(
                    class_id
                ),
                "school_id": str(
                    school["_id"]
                ),
                "status": "active",
            }
        )

        if not class_doc:
            raise APIError(
                "Class does not belong to this school.",
                403,
                "class_access_denied",
            )

        data = {
            **data,
            "class_name": class_doc.get(
                "name",
                data.get(
                    "class_name",
                    "",
                ),
            ),
        }

    document = student_document(
        school["_id"],
        data,
    )

    result = collection(
        STUDENTS
    ).insert_one(
        document
    )

    document["_id"] = (
        result.inserted_id
    )

    log_action(
        user_id,
        "elimu.student.created",
        "student",
        result.inserted_id,
    )

    return _ser(
        document
    )


def students(
    user_id,
    class_name=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        ),
        "status": "active",
    }

    if class_name:
        query["class_name"] = str(
            class_name
        ).strip()

    docs = (
        collection(STUDENTS)
        .find(query)
        .sort(
            [
                ("class_name", 1),
                ("full_name", 1),
            ]
        )
    )

    return _many(
        docs
    )


def get_student(
    user_id,
    student_id,
):
    school = _school_document(
        user_id
    )

    doc = collection(
        STUDENTS
    ).find_one(
        {
            "_id": _oid(
                student_id
            ),
            "school_id": str(
                school["_id"]
            ),
        }
    )

    if not doc:
        raise APIError(
            "Student not found.",
            404,
            "student_not_found",
        )

    return _ser(
        doc
    )


def update_student(
    user_id,
    student_id,
    data,
):
    school = _school_document(
        user_id
    )

    school_id = _school_id(school)
    student_oid = _oid(student_id)

    existing = collection(
        STUDENTS
    ).find_one(
        {
            "_id": student_oid,
            "school_id": school_id,
        }
    )

    if not existing:
        raise APIError(
            "Student not found.",
            404,
            "student_not_found",
        )

    allowed = {
        "admission_number",
        "full_name",
        "gender",
        "date_of_birth",
        "class_id",
        "class_name",
        "guardian_name",
        "guardian_phone",
        "guardian_email",
        "county",
        "town",
        "address",
        "status",
        "student_code",
        "stream",
        "enrollment_date",
        "leaving_date",
        "student_duration",
        "course_name",
        "course_completed",
        "course_completed_at",
        "completion_status",
    }

    update = {
        key: value
        for key, value in data.items()
        if key in allowed
    }

    if not update:
        raise APIError(
            "No valid student fields were supplied.",
            422,
            "validation_error",
        )

    if "admission_number" in update:
        admission_number = _text(
            update["admission_number"]
        )

        if not admission_number:
            raise APIError(
                "Admission number cannot be empty.",
                422,
                "validation_error",
            )

        duplicate = collection(
            STUDENTS
        ).find_one(
            {
                "_id": {"$ne": student_oid},
                "school_id": school_id,
                "admission_number": admission_number,
            }
        )

        if duplicate:
            raise APIError(
                "A student with this admission number already exists.",
                409,
                "student_exists",
            )

        update["admission_number"] = admission_number

    if update.get("class_id"):
        target_class = collection(
            CLASSES
        ).find_one(
            {
                "_id": _oid(update["class_id"]),
                "school_id": school_id,
                "status": "active",
            }
        )

        if not target_class:
            raise APIError(
                "Class does not belong to this school.",
                403,
                "class_access_denied",
            )

        update["class_id"] = str(
            target_class["_id"]
        )
        update["class_name"] = target_class.get(
            "name",
            update.get(
                "class_name",
                existing.get(
                    "class_name",
                    "",
                ),
            ),
        )

    elif "class_name" in update:
        class_name = _text(
            update["class_name"]
        )

        if class_name:
            target_class = collection(
                CLASSES
            ).find_one(
                {
                    "school_id": school_id,
                    "name": class_name,
                    "status": "active",
                }
            )

            if not target_class:
                raise APIError(
                    "Class does not belong to this school.",
                    403,
                    "class_access_denied",
                )

            update["class_id"] = str(
                target_class["_id"]
            )
            update["class_name"] = target_class.get(
                "name",
                class_name,
            )

    if "status" in update:
        status = _lower(
            update["status"]
        )

        if status not in STUDENT_STATUSES:
            raise APIError(
                "Invalid student status.",
                422,
                "validation_error",
            )

        update["status"] = status

    now = now_utc()
    existing_status = _lower(existing.get("status"), "active")
    requested_status = _lower(update.get("status"), existing_status)
    update_ops = {"$set": update}
    if requested_status == "inactive":
        if existing_status != "inactive" or not (existing.get("inactive_since") or (existing.get("lifecycle") or {}).get("inactive_since")):
            update["inactive_since"] = now
            update["status_changed_at"] = now
            update["lifecycle.status_changed_at"] = now
            update["lifecycle.inactive_since"] = now
        elif existing.get("inactive_since"):
            update.setdefault("inactive_since", existing.get("inactive_since"))
    elif requested_status in {"active", "graduated", "transferred", "suspended"} and existing_status == "inactive":
        update_ops["$unset"] = {
            "inactive_since": "",
            "lifecycle.inactive_since": "",
            "lifecycle.parent_reminder_sent_at": "",
            "lifecycle.parent_response_deadline": "",
            "lifecycle.parent_response_at": "",
            "lifecycle.parent_response_kind": "",
            "lifecycle.registrar_review_requested_at": "",
        }
        update["status_changed_at"] = now
        update["lifecycle.status_changed_at"] = now

    if update.get("course_completed") is True or requested_status == "graduated":
        update["course_completed"] = True
        update["completion_status"] = "successful"
        update.setdefault("course_completed_at", existing.get("course_completed_at") or now.isoformat())
    update["updated_at"] = now
    update_ops["$set"] = update

    doc = collection(
        STUDENTS
    ).find_one_and_update(
        {
            "_id": student_oid,
            "school_id": school_id,
        },
        update_ops,
        return_document=ReturnDocument.AFTER,
    )

    if not doc:
        raise APIError(
            "Student not found.",
            404,
            "student_not_found",
        )

    log_action(
        user_id,
        "elimu.student.updated",
        "student",
        doc["_id"],
    )

    return _ser(
        doc
    )



# =========================================================
# LESSONS
# =========================================================

def create_lesson(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )

    document = lesson_document(
        user_id,
        school["_id"],
        data,
    )

    result = collection(
        LESSONS
    ).insert_one(
        document
    )

    document["_id"] = (
        result.inserted_id
    )

    log_action(
        user_id,
        "elimu.lesson.created",
        "lesson",
        result.inserted_id,
    )

    return _ser(
        document
    )


def lessons(
    user_id,
    subject=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        )
    }

    if subject:
        query["subject"] = str(
            subject
        ).strip()

    docs = (
        collection(LESSONS)
        .find(query)
        .sort(
            "created_at",
            -1,
        )
    )

    return _many(
        docs
    )


# =========================================================
# ASSIGNMENTS
# =========================================================

def create_assignment(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )

    document = assignment_document(
        user_id,
        school["_id"],
        data,
    )

    result = collection(
        ASSIGNMENTS
    ).insert_one(
        document
    )

    document["_id"] = (
        result.inserted_id
    )

    log_action(
        user_id,
        "elimu.assignment.created",
        "assignment",
        result.inserted_id,
    )

    return _ser(
        document
    )


def assignments(
    user_id,
    class_name=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        )
    }

    if class_name:
        query["class_name"] = str(
            class_name
        ).strip()

    docs = (
        collection(ASSIGNMENTS)
        .find(query)
        .sort(
            "created_at",
            -1,
        )
    )

    return _many(
        docs
    )


# =========================================================
# ATTENDANCE
# =========================================================

def mark_attendance(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )

    student = collection(
        STUDENTS
    ).find_one(
        {
            "_id": _oid(
                data["student_id"]
            ),
            "school_id": str(
                school["_id"]
            ),
            "status": "active",
        }
    )

    if not student:
        raise APIError(
            "Student not found in this school.",
            404,
            "student_not_found",
        )

    query = {
        "school_id": str(
            school["_id"]
        ),
        "student_id": str(
            student["_id"]
        ),
        "date": data["date"],
    }

    document = attendance_document(
        user_id,
        school["_id"],
        student,
        data,
    )

    result = collection(
        ATTENDANCE
    ).find_one_and_update(
        query,
        {
            "$set": document
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )

    log_action(
        user_id,
        "elimu.attendance.marked",
        "attendance",
        result["_id"],
        {
            "student_id": str(
                student["_id"]
            ),
            "date": data["date"],
        },
    )

    return _ser(
        result
    )


def attendance(
    user_id,
    *,
    student_id=None,
    class_name=None,
    start_date=None,
    end_date=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        )
    }

    if student_id:
        query["student_id"] = str(
            student_id
        )

    if class_name:
        query["class_name"] = str(
            class_name
        ).strip()

    if start_date or end_date:

        date_query = {}

        if start_date:
            date_query["$gte"] = start_date

        if end_date:
            date_query["$lte"] = end_date

        query["date"] = date_query

    docs = (
        collection(ATTENDANCE)
        .find(query)
        .sort(
            [
                ("date", -1),
                ("student_name", 1),
            ]
        )
    )

    return _many(
        docs
    )


# =========================================================
# ASSESSMENTS
# =========================================================

def create_assessment(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )
    require_school_academic_setup(user_id)

    student = collection(
        STUDENTS
    ).find_one(
        {
            "_id": _oid(
                data["student_id"]
            ),
            "school_id": str(
                school["_id"]
            ),
            "status": "active",
        }
    )

    if not student:
        raise APIError(
            "Student not found in this school.",
            404,
            "student_not_found",
        )

    document = assessment_document(
        user_id,
        school["_id"],
        student,
        data,
    )

    result = collection(
        ASSESSMENTS
    ).insert_one(
        document
    )

    document["_id"] = (
        result.inserted_id
    )

    log_action(
        user_id,
        "elimu.assessment.created",
        "assessment",
        result.inserted_id,
        {
            "student_id": str(
                student["_id"]
            ),
            "subject": data[
                "subject"
            ],
        },
    )

    return _ser(
        document
    )


def assessments(
    user_id,
    *,
    student_id=None,
    class_name=None,
    subject=None,
    academic_year=None,
    term=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        )
    }

    if student_id:
        query["student_id"] = str(
            student_id
        )

    if class_name:
        query["class_name"] = str(
            class_name
        ).strip()

    if subject:
        query["subject"] = str(
            subject
        ).strip()

    if academic_year:
        query["academic_year"] = str(
            academic_year
        ).strip()

    if term:
        query["term"] = str(
            term
        ).strip()

    docs = (
        collection(ASSESSMENTS)
        .find(query)
        .sort(
            [
                ("created_at", -1),
                ("student_name", 1),
            ]
        )
    )

    return _many(
        docs
    )


def assessment_performance(
    user_id,
    *,
    academic_year=None,
    term=None,
    class_name=None,
    subject=None,
    assessment_name=None,
    search=None,
    page=1,
    page_size=50,
):
    """Return a school-scoped, paginated assessment register and live aggregates."""
    school = _school_document(user_id)
    query = {"school_id": str(school["_id"])}
    for key, value in (
        ("academic_year", academic_year),
        ("term", term),
        ("class_name", class_name),
        ("subject", subject),
        ("assessment_name", assessment_name),
    ):
        if value:
            query[key] = str(value).strip()

    if search:
        escaped = str(search).strip()
        if escaped:
            import re
            pattern = {"$regex": re.escape(escaped), "$options": "i"}
            query["$or"] = [
                {"student_name": pattern},
                {"admission_number": pattern},
                {"class_name": pattern},
                {"subject": pattern},
                {"assessment_name": pattern},
            ]

    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 50)))
    assessments_collection = collection(ASSESSMENTS)
    total = assessments_collection.count_documents(query)
    records = _many(
        assessments_collection.find(query)
        .sort([("created_at", -1), ("student_name", 1)])
        .skip((page - 1) * page_size)
        .limit(page_size)
    )

    # Normalize percentages server-side. Legacy records without percentage
    # are derived from score/max_score; invalid and missing marks stay null.
    percentage_stage = {
        "$addFields": {
            "_analysis_percentage": {
                "$ifNull": [
                    {"$convert": {
                        "input": "$percentage",
                        "to": "double",
                        "onError": None,
                        "onNull": None,
                    }},
                    {"$cond": [
                        {"$and": [
                            {"$ne": ["$score", None]},
                            {"$gt": [
                                {"$convert": {
                                    "input": "$max_score",
                                    "to": "double",
                                    "onError": 0,
                                    "onNull": 0,
                                }},
                                0,
                            ]},
                        ]},
                        {"$multiply": [
                            {"$divide": [
                                {"$convert": {
                                    "input": "$score",
                                    "to": "double",
                                    "onError": 0,
                                    "onNull": 0,
                                }},
                                {"$convert": {
                                    "input": "$max_score",
                                    "to": "double",
                                    "onError": 0,
                                    "onNull": 0,
                                }},
                            ]},
                            100,
                        ]},
                        None,
                    ]},
                ]
            }
        }
    }
    valid_match = {"$match": {"_analysis_percentage": {"$gte": 0, "$lte": 100}}}

    overall_pipeline = [
        {"$match": query},
        percentage_stage,
        valid_match,
        {"$group": {
            "_id": {"$ifNull": ["$student_id", "$admission_number"]},
            "learner_mean": {"$avg": "$_analysis_percentage"},
        }},
        {"$group": {
            "_id": None,
            "mean": {"$avg": "$learner_mean"},
            "learners": {"$sum": 1},
        }},
    ]
    overall_rows = list(assessments_collection.aggregate(overall_pipeline))
    overall = overall_rows[0] if overall_rows else {}

    class_pipeline = [
        {"$match": query},
        percentage_stage,
        valid_match,
        {"$group": {
            "_id": {
                "class": {"$ifNull": ["$class_name", "Class not recorded"]},
                "student": {"$ifNull": ["$student_id", "$admission_number"]},
            },
            "learner_mean": {"$avg": "$_analysis_percentage"},
        }},
        {"$group": {
            "_id": "$_id.class",
            "mean": {"$avg": "$learner_mean"},
            "learners": {"$sum": 1},
        }},
        {"$sort": {"mean": -1, "_id": 1}},
    ]
    class_stats = list(assessments_collection.aggregate(class_pipeline))

    subject_pipeline = [
        {"$match": query},
        percentage_stage,
        valid_match,
        {"$group": {
            "_id": {"$ifNull": ["$subject", "Subject not recorded"]},
            "mean": {"$avg": "$_analysis_percentage"},
            "records": {"$sum": 1},
        }},
        {"$sort": {"mean": 1, "_id": 1}},
    ]
    subject_stats = list(assessments_collection.aggregate(subject_pipeline))

    filter_options = {
        "academic_years": sorted(
            [str(value).strip() for value in assessments_collection.distinct("academic_year", {"school_id": str(school["_id"])}) if value],
            reverse=True,
        ),
        "terms": sorted(
            [str(value).strip() for value in assessments_collection.distinct("term", {"school_id": str(school["_id"])}) if value]
        ),
        "classes": sorted(
            [str(value).strip() for value in assessments_collection.distinct("class_name", {"school_id": str(school["_id"])}) if value]
        ),
        "subjects": sorted(
            [str(value).strip() for value in assessments_collection.distinct("subject", {"school_id": str(school["_id"])}) if value]
        ),
        "assessments": sorted(
            [str(value).strip() for value in assessments_collection.distinct("assessment_name", {"school_id": str(school["_id"])}) if value]
        ),
    }

    return {
        "records": records,
        "filter_options": filter_options,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
            "has_next": page * page_size < total,
            "has_previous": page > 1,
        },
        "analytics": {
            "overall_mean": round(overall["mean"], 2) if overall.get("mean") is not None else None,
            "learners_assessed": int(overall.get("learners", 0)),
            "classes": [
                {
                    "class_name": row.get("_id"),
                    "mean": round(row["mean"], 2) if row.get("mean") is not None else None,
                    "learners": int(row.get("learners", 0)),
                }
                for row in class_stats
            ],
            "subjects": [
                {
                    "subject": row.get("_id"),
                    "mean": round(row["mean"], 2) if row.get("mean") is not None else None,
                    "records": int(row.get("records", 0)),
                }
                for row in subject_stats
            ],
        },
    }


def assessment_performance_trends(user_id, *, class_name=None, subject=None, academic_year=None):
    """Return school-scoped, learner-balanced trends across recorded periods."""
    school = _school_document(user_id)
    school_id = str(school["_id"])
    query = {"school_id": school_id}
    for key, value in (("class_name", class_name), ("subject", subject), ("academic_year", academic_year)):
        if value:
            query[key] = str(value).strip()

    assessments_collection = collection(ASSESSMENTS)
    percentage_stage = {
        "$addFields": {
            "_analysis_percentage": {
                "$ifNull": [
                    {"$convert": {"input": "$percentage", "to": "double", "onError": None, "onNull": None}},
                    {"$cond": [
                        {"$and": [
                            {"$ne": ["$score", None]},
                            {"$gt": [
                                {"$convert": {"input": "$max_score", "to": "double", "onError": 0, "onNull": 0}},
                                0,
                            ]},
                        ]},
                        {"$multiply": [
                            {"$divide": [
                                {"$convert": {"input": "$score", "to": "double", "onError": 0, "onNull": 0}},
                                {"$convert": {"input": "$max_score", "to": "double", "onError": 0, "onNull": 0}},
                            ]},
                            100,
                        ]},
                        None,
                    ]},
                ]
            },
            "_trend_year": {"$ifNull": ["$academic_year", "Year not recorded"]},
            "_trend_term": {"$ifNull": ["$term", "Term not recorded"]},
            "_trend_class": {"$ifNull": ["$class_name", "Class not recorded"]},
            "_trend_subject": {"$ifNull": ["$subject", "Subject not recorded"]},
        }
    }
    valid_match = {"$match": {"_analysis_percentage": {"$gte": 0, "$lte": 100}}}

    def base_group(extra_fields):
        return [
            {"$match": query},
            percentage_stage,
            valid_match,
            {"$group": {
                "_id": {
                    "year": "$_trend_year",
                    "term": "$_trend_term",
                    "learner": {"$ifNull": ["$student_id", {"$ifNull": ["$admission_number", "$_id"]}]},
                    **extra_fields,
                },
                "learner_mean": {"$avg": "$_analysis_percentage"},
                "records": {"$sum": 1},
            }},
        ]

    school_pipeline = base_group({})
    school_pipeline.extend([
        {"$group": {
            "_id": {"year": "$_id.year", "term": "$_id.term"},
            "mean": {"$avg": "$learner_mean"},
            "learners": {"$sum": 1},
            "records": {"$sum": "$records"},
        }},
        {"$sort": {"_id.year": 1, "_id.term": 1}},
    ])
    class_pipeline = base_group({"class": "$_trend_class"})
    class_pipeline.extend([
        {"$group": {
            "_id": {"year": "$_id.year", "term": "$_id.term", "class": "$_id.class"},
            "mean": {"$avg": "$learner_mean"},
            "learners": {"$sum": 1},
        }},
        {"$sort": {"_id.year": 1, "_id.term": 1, "_id.class": 1}},
    ])
    subject_pipeline = base_group({"subject": "$_trend_subject"})
    subject_pipeline.extend([
        {"$group": {
            "_id": {"year": "$_id.year", "term": "$_id.term", "subject": "$_id.subject"},
            "mean": {"$avg": "$learner_mean"},
            "learners": {"$sum": 1},
        }},
        {"$sort": {"_id.year": 1, "_id.term": 1, "_id.subject": 1}},
    ])

    school_rows = list(assessments_collection.aggregate(school_pipeline))
    class_rows = list(assessments_collection.aggregate(class_pipeline))
    subject_rows = list(assessments_collection.aggregate(subject_pipeline))

    def label(row):
        key = row.get("_id") or {}
        return str(key.get("year") or "Year not recorded") + " · " + str(key.get("term") or "Term not recorded")

    def rounded(value):
        return round(float(value), 2) if value is not None else None

    periods = [{
        "academic_year": row.get("_id", {}).get("year"),
        "term": row.get("_id", {}).get("term"),
        "label": label(row),
        "mean": rounded(row.get("mean")),
        "learners": int(row.get("learners", 0)),
        "assessment_records": int(row.get("records", 0)),
    } for row in school_rows]
    class_trends = [{
        "academic_year": row.get("_id", {}).get("year"),
        "term": row.get("_id", {}).get("term"),
        "class_name": row.get("_id", {}).get("class"),
        "label": label(row),
        "mean": rounded(row.get("mean")),
        "learners": int(row.get("learners", 0)),
    } for row in class_rows]
    subject_trends = [{
        "academic_year": row.get("_id", {}).get("year"),
        "term": row.get("_id", {}).get("term"),
        "subject": row.get("_id", {}).get("subject"),
        "label": label(row),
        "mean": rounded(row.get("mean")),
        "learners": int(row.get("learners", 0)),
    } for row in subject_rows]

    change = None
    if len(periods) >= 2 and periods[-1]["mean"] is not None and periods[-2]["mean"] is not None:
        change = round(periods[-1]["mean"] - periods[-2]["mean"], 2)
    direction = (
        "improving" if change is not None and change > 0 else
        "declining" if change is not None and change < 0 else
        "unchanged" if change == 0 else "insufficient_history"
    )
    return {
        "periods": periods,
        "class_trends": class_trends,
        "subject_trends": subject_trends,
        "summary": {
            "periods_recorded": len(periods),
            "latest_mean": periods[-1]["mean"] if periods else None,
            "previous_mean": periods[-2]["mean"] if len(periods) >= 2 else None,
            "change_percentage_points": change,
            "direction": direction,
        },
        "filters": {"class_name": class_name, "subject": subject, "academic_year": academic_year},
        "methodology": "Each learner is averaged within each academic period before the period mean is calculated. Missing and out-of-range percentages are excluded.",
    }


def assessment_learner_insights(
    user_id,
    *,
    class_name=None,
    subject=None,
    academic_year=None,
    page=1,
    page_size=50,
    reference_threshold=50,
):
    """Summarize individual learner performance from valid, school-scoped marks."""
    school = _school_document(user_id)
    school_id = str(school["_id"])
    query = {"school_id": school_id}
    for key, value in (("class_name", class_name), ("subject", subject), ("academic_year", academic_year)):
        if value:
            query[key] = str(value).strip()

    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 50)))
    threshold = min(100.0, max(0.0, float(reference_threshold)))
    percentage = {
        "$ifNull": [
            {"$convert": {"input": "$percentage", "to": "double", "onError": None, "onNull": None}},
            {"$cond": [
                {"$and": [
                    {"$ne": ["$score", None]},
                    {"$gt": [
                        {"$convert": {"input": "$max_score", "to": "double", "onError": 0, "onNull": 0}},
                        0,
                    ]},
                ]},
                {"$multiply": [
                    {"$divide": [
                        {"$convert": {"input": "$score", "to": "double", "onError": 0, "onNull": 0}},
                        {"$convert": {"input": "$max_score", "to": "double", "onError": 0, "onNull": 0}},
                    ]},
                    100,
                ]},
                None,
            ]},
        ]
    }
    pipeline = [
        {"$match": query},
        {"$addFields": {
            "_analysis_percentage": percentage,
            "_period_year": {"$ifNull": ["$academic_year", "Year not recorded"]},
            "_period_term": {"$ifNull": ["$term", "Term not recorded"]},
            "_learner_key": {"$ifNull": [
                "$student_id",
                {"$ifNull": ["$admission_number", "$_id"]},
            ]},
        }},
        {"$match": {"_analysis_percentage": {"$gte": 0, "$lte": 100}}},
        {"$group": {
            "_id": {
                "learner": "$_learner_key",
                "year": "$_period_year",
                "term": "$_period_term",
                "subject": {"$ifNull": ["$subject", "Subject not recorded"]},
            },
            "mean": {"$avg": "$_analysis_percentage"},
            "records": {"$sum": 1},
            "student_id": {"$first": "$student_id"},
            "student_name": {"$first": "$student_name"},
            "admission_number": {"$first": "$admission_number"},
            "class_name": {"$first": "$class_name"},
        }},
        {"$sort": {"_id.year": 1, "_id.term": 1, "_id.subject": 1}},
    ]
    grouped = list(collection(ASSESSMENTS).aggregate(pipeline))

    learners = {}
    for row in grouped:
        key = row.get("_id") or {}
        learner_key = str(key.get("learner"))
        learner = learners.setdefault(learner_key, {
            "student_id": str(row.get("student_id")) if row.get("student_id") is not None else None,
            "student_name": row.get("student_name") if row.get("student_id") or row.get("admission_number") else "Unlinked assessment record",
            "admission_number": row.get("admission_number") or "",
            "class_name": row.get("class_name") or "Class not recorded",
            "period_subjects": {},
            "subjects": {},
            "assessment_records": 0,
        })
        period_key = (str(key.get("year")), str(key.get("term")))
        period = learner["period_subjects"].setdefault(period_key, {})
        subject_name = str(key.get("subject") or "Subject not recorded")
        mean = float(row.get("mean") or 0)
        period[subject_name] = mean
        subject_periods = learner["subjects"].setdefault(subject_name, [])
        subject_periods.append({
            "academic_year": period_key[0],
            "term": period_key[1],
            "mean": round(mean, 2),
        })
        learner["assessment_records"] += int(row.get("records", 0))

    results = []
    for learner in learners.values():
        period_rows = []
        for (year, term), subject_means in sorted(learner["period_subjects"].items()):
            values = list(subject_means.values())
            period_rows.append({
                "academic_year": year,
                "term": term,
                "label": year + " · " + term,
                "mean": round(sum(values) / len(values), 2) if values else None,
                "subjects_recorded": len(values),
            })
        latest = period_rows[-1] if period_rows else None
        previous = period_rows[-2] if len(period_rows) > 1 else None
        change = round(latest["mean"] - previous["mean"], 2) if latest and previous else None
        subject_summary = []
        for subject_name, rows in sorted(learner["subjects"].items()):
            subject_latest = rows[-1]
            subject_previous = rows[-2] if len(rows) > 1 else None
            subject_change = round(subject_latest["mean"] - subject_previous["mean"], 2) if subject_previous else None
            subject_summary.append({
                "subject": subject_name,
                "latest_mean": subject_latest["mean"],
                "change_percentage_points": subject_change,
                "periods_recorded": len(rows),
                "below_reference": subject_latest["mean"] < threshold,
                "declining": subject_change is not None and subject_change < 0,
            })
        below_reference = bool(latest and latest["mean"] < threshold)
        declining = change is not None and change < 0
        status = "needs_review" if below_reference or declining else (
            "insufficient_history" if not previous else (
                "improving" if change > 0 else "stable"
            )
        )
        results.append({
            "student_id": learner["student_id"],
            "student_name": learner["student_name"],
            "admission_number": learner["admission_number"],
            "class_name": learner["class_name"],
            "latest_mean": latest["mean"] if latest else None,
            "previous_mean": previous["mean"] if previous else None,
            "change_percentage_points": change,
            "periods_recorded": len(period_rows),
            "assessment_records": learner["assessment_records"],
            "status": status,
            "below_reference": below_reference,
            "declining": declining,
            "periods": period_rows,
            "subjects": subject_summary,
        })

    results.sort(key=lambda item: (
        item["status"] != "needs_review",
        item["latest_mean"] if item["latest_mean"] is not None else 101,
        item["student_name"].casefold(),
    ))
    total = len(results)
    start = (page - 1) * page_size
    return {
        "learners": results[start:start + page_size],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "pages": (total + page_size - 1) // page_size,
        },
        "summary": {
            "learners_with_valid_marks": total,
            "needs_review": sum(item["status"] == "needs_review" for item in results),
            "declining": sum(item["declining"] for item in results),
            "below_reference": sum(item["below_reference"] for item in results),
            "insufficient_history": sum(item["status"] == "insufficient_history" for item in results),
        },
        "reference_threshold": threshold,
        "methodology": "Valid marks are averaged per learner and subject within each recorded academic year/term. Learner means weight each recorded subject equally. A score below the configured reference threshold or any negative change from the immediately previous recorded period is flagged for teacher review; this is an operational signal, not a formal grade or diagnosis.",
        "filters": {"class_name": class_name, "subject": subject, "academic_year": academic_year},
    }


# =========================================================
# FEES
# =========================================================

def create_fee(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )
    school_id = _school_id(school)

    payload = {
        **data,
        "school_id": school_id,
    }

    if data.get("student_id"):
        student = collection(
            STUDENTS
        ).find_one(
            {
                "_id": _oid(
                    data["student_id"]
                ),
                "school_id": school_id,
            }
        )

        if not student:
            raise APIError(
                "Student does not belong to this school.",
                403,
                "student_access_denied",
            )

        payload["student_id"] = str(
            student["_id"]
        )
        payload["student_user_id"] = student.get(
            "student_user_id",
            "",
        )
        payload["student_name"] = student.get(
            "full_name",
            "",
        )
        payload["admission_number"] = student.get(
            "admission_number",
            "",
        )
        payload["class_name"] = student.get(
            "class_name",
            "",
        )

    amount = _safe_float(
        payload.get("amount"),
        0.0,
    )
    amount_paid = _safe_float(
        payload.get("amount_paid"),
        0.0,
    )
    amount_paid = max(
        0.0,
        min(
            amount_paid,
            amount,
        ),
    )

    payload["amount"] = amount
    payload["amount_paid"] = amount_paid
    payload["balance"] = round(
        max(
            amount - amount_paid,
            0.0,
        ),
        2,
    )

    if payload["balance"] == 0 and amount > 0:
        payload["status"] = "paid"
    elif amount_paid > 0:
        payload["status"] = "partial"
    else:
        payload.setdefault(
            "status",
            "pending",
        )

    document = fee_document(
        user_id,
        payload,
    )

    # Additive accounting fields keep old model deployments compatible.
    document["amount"] = amount
    document["amount_paid"] = amount_paid
    document["balance"] = round(
        max(
            amount - amount_paid,
            0.0,
        ),
        2,
    )
    document.setdefault(
        "currency",
        payload.get(
            "currency",
            DEFAULT_CURRENCY,
        ),
    )
    document.setdefault(
        "status",
        payload.get(
            "status",
            "pending",
        ),
    )

    result = collection(
        FEES
    ).insert_one(
        document
    )

    document["_id"] = result.inserted_id

    log_action(
        user_id,
        "elimu.fee.created",
        "fee",
        result.inserted_id,
    )

    return _ser(
        document
    )



def student_fees(
    user_id,
    status=None,
):
    school = _school_document(
        user_id
    )

    query = {
        "school_id": str(
            school["_id"]
        )
    }

    if status:
        query["status"] = str(
            status
        ).strip().lower()

    docs = (
        collection(FEES)
        .find(query)
        .sort(
            "created_at",
            -1,
        )
    )

    return _many(
        docs
    )


# =========================================================
# CBC PROJECTS
# =========================================================

def create_cbc_project(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )
    school_id = _school_id(school)

    payload = {
        **data,
        "school_id": school_id,
        "teacher_user_id": str(user_id),
    }

    if data.get("student_id"):
        student = collection(
            STUDENTS
        ).find_one(
            {
                "_id": _oid(
                    data["student_id"]
                ),
                "school_id": school_id,
            }
        )

        if not student:
            raise APIError(
                "Student does not belong to this school.",
                403,
                "student_access_denied",
            )

        payload["student_id"] = str(
            student["_id"]
        )
        payload["student_user_id"] = student.get(
            "student_user_id",
            "",
        )
        payload["student_name"] = student.get(
            "full_name",
            "",
        )
        payload["admission_number"] = student.get(
            "admission_number",
            "",
        )
        payload["class_name"] = student.get(
            "class_name",
            "",
        )

    document = cbc_project_document(
        user_id,
        payload,
    )

    document.setdefault(
        "school_id",
        school_id,
    )
    document.setdefault(
        "teacher_user_id",
        str(user_id),
    )

    result = collection(
        CBC
    ).insert_one(
        document
    )

    document["_id"] = result.inserted_id

    log_action(
        user_id,
        "elimu.cbc.project.created",
        "cbc_project",
        result.inserted_id,
    )

    return _ser(
        document
    )



def student_projects(
    user_id,
):
    school = _school_document(
        user_id
    )

    docs = (
        collection(CBC)
        .find(
            {
                "school_id": str(
                    school["_id"]
                )
            }
        )
        .sort(
            "created_at",
            -1,
        )
    )

    return _many(
        docs
    )


# =========================================================
# EVENTS
# =========================================================

def create_event(
    user_id,
    data,
):
    school = _school_document(
        user_id
    )

    payload = _normalize_event_payload(
        data
    )
    payload["created_by"] = str(
        user_id
    )

    payload["calendar_year"] = (
        payload.get("calendar_year")
        or payload.get("academic_year")
        or (
            _text(
                payload.get("start_date")
            )[:4]
            if payload.get("start_date")
            else ""
        )
    )

    document = event_document(
        user_id,
        school["_id"],
        payload,
    )

    # Preserve upgraded metadata even while older model code is being rolled out.
    document.setdefault(
        "schema_version",
        ELIMU_VERSION,
    )
    document.setdefault(
        "recurrence",
        payload["recurrence"],
    )
    document.setdefault(
        "visibility",
        payload.get(
            "visibility",
            "school",
        ),
    )
    document.setdefault(
        "all_day",
        _safe_bool(
            payload.get(
                "all_day"
            ),
            False,
        ),
    )
    document.setdefault(
        "reminder_minutes",
        max(
            0,
            int(
                _safe_float(
                    payload.get(
                        "reminder_minutes"
                    ),
                    0,
                )
            ),
        ),
    )
    document.setdefault(
        "calendar_year",
        payload.get(
            "calendar_year",
            "",
        ),
    )
    document.setdefault(
        "created_by",
        str(user_id),
    )

    result = collection(
        EVENTS
    ).insert_one(
        document
    )

    document["_id"] = result.inserted_id

    log_action(
        user_id,
        "elimu.event.created",
        "school_event",
        result.inserted_id,
    )

    return _ser(
        document
    )


def events(
    user_id,
    *,
    year=None,
    event_type=None,
):
    school = _school_document(
        user_id
    )

    school_id = _school_id(
        school
    )

    query = {
        "school_id": school_id,
        "status": {
            "$ne": "cancelled"
        },
    }

    if year:
        year_value = _text(
            year
        )
        query["$or"] = [
            {
                "calendar_year": year_value
            },
            {
                "start_date": {
                    "$regex": f"^{year_value}"
                }
            },
        ]

    if event_type:
        query["event_type"] = _lower(
            event_type
        )

    docs = (
        collection(
            EVENTS
        )
        .find(
            query
        )
        .sort(
            [
                (
                    "start_date",
                    1,
                ),
                (
                    "created_at",
                    -1,
                ),
            ]
        )
    )

    return _many(
        docs
    )


def update_event(
    user_id,
    event_id,
    data,
):
    school = _school_document(
        user_id
    )

    school_id = _school_id(
        school
    )

    allowed = {
        "title",
        "event_type",
        "description",
        "start_date",
        "end_date",
        "location",
        "organizer",
        "academic_year",
        "term",
        "is_annual",
        "status",
        "recurrence",
        "visibility",
        "all_day",
        "reminder_minutes",
        "calendar_year",
    }

    update = {
        key: value
        for key, value in data.items()
        if key in allowed
    }

    if not update:
        raise APIError(
            "No valid event fields were supplied.",
            422,
            "validation_error",
        )

    if "status" in update:
        status = _lower(
            update["status"]
        )

        if status not in EVENT_STATUSES:
            raise APIError(
                "Invalid event status.",
                422,
                "validation_error",
            )

        update["status"] = status

    if (
        "is_annual" in update
        or "recurrence" in update
    ):
        annual = _safe_bool(
            update.get(
                "is_annual"
            ),
            False,
        )

        recurrence = update.get(
            "recurrence"
        )

        if not isinstance(
            recurrence,
            dict,
        ):
            recurrence = {
                "type": (
                    "annual"
                    if annual
                    else "none"
                )
            }

        recurrence = {
            "type": _lower(
                recurrence.get(
                    "type",
                    (
                        "annual"
                        if annual
                        else "none"
                    ),
                ),
                (
                    "annual"
                    if annual
                    else "none"
                ),
            ),
            **recurrence,
        }

        update["recurrence"] = recurrence
        update["is_annual"] = annual

    if (
        "calendar_year" not in update
        and update.get("academic_year")
    ):
        update["calendar_year"] = _text(
            update["academic_year"]
        )

    if "reminder_minutes" in update:
        update["reminder_minutes"] = max(
            0,
            int(
                _safe_float(
                    update["reminder_minutes"],
                    0,
                )
            ),
        )

    update["updated_at"] = now_utc()

    doc = collection(
        EVENTS
    ).find_one_and_update(
        {
            "_id": _oid(
                event_id
            ),
            "school_id": school_id,
        },
        {
            "$set": update
        },
        return_document=ReturnDocument.AFTER,
    )

    if not doc:
        raise APIError(
            "Event not found.",
            404,
            "event_not_found",
        )

    log_action(
        user_id,
        "elimu.event.updated",
        "school_event",
        doc["_id"],
    )

    return _ser(
        doc
    )



def delete_event(
    user_id,
    event_id,
):
    school = _school_document(
        user_id
    )

    result = collection(
        EVENTS
    ).update_one(
        {
            "_id": _oid(
                event_id
            ),
            "school_id": str(
                school["_id"]
            ),
        },
        {
            "$set": {
                "status": "cancelled",
                "updated_at": now_utc(),
            }
        },
    )

    if result.matched_count != 1:
        raise APIError(
            "Event not found.",
            404,
            "event_not_found",
        )

    log_action(
        user_id,
        "elimu.event.deleted",
        "school_event",
        event_id,
    )

    return {
        "deleted": True,
        "id": str(
            event_id
        ),
    }


# =========================================================
# REPORT HELPERS
# =========================================================

def _school_header(
    school,
):
    return {
        "name": school.get(
            "name",
            "",
        ),
        "code": school.get(
            "code",
            "",
        ),
        "registration_number": school.get(
            "registration_number",
            "",
        ),
        "school_type": school.get(
            "school_type",
            "",
        ),
        "motto": school.get(
            "motto",
            "",
        ),
        "mission": school.get(
            "mission",
            "",
        ),
        "vision": school.get(
            "vision",
            "",
        ),
        "principal_name": school.get(
            "principal_name",
            "",
        ),
        "administrator_name": school.get(
            "administrator_name",
            "",
        ),
        "phone": school.get(
            "phone",
            "",
        ),
        "email": school.get(
            "email",
            "",
        ),
        "website": school.get(
            "website",
            "",
        ),
        "postal_address": school.get(
            "postal_address",
            "",
        ),
        "location": school.get(
            "location",
            "",
        ),
        "county": school.get(
            "county",
            "",
        ),
        "town": school.get(
            "town",
            "",
        ),
        "country": school.get(
            "country",
            DEFAULT_COUNTRY,
        ),
        "logo_url": school.get(
            "logo_url",
            "",
        ),
    }


def _performance_band(
    percentage,
):
    if percentage is None:
        return "Not assessed"

    try:
        percentage = float(
            percentage
        )
    except (
        TypeError,
        ValueError,
    ):
        return "Not assessed"

    if percentage >= 80:
        return "Outstanding"

    if percentage >= 70:
        return "Very Good"

    if percentage >= 60:
        return "Good"

    if percentage >= 50:
        return "Developing"

    return "Needs Support"


def _report_branding(
    school,
):
    branding = school.get(
        "report_branding"
    )

    if not isinstance(
        branding,
        dict,
    ):
        branding = {}

    return {
        "logo_url": branding.get(
            "logo_url"
        ) or school.get(
            "logo_url",
            "",
        ),
        "primary_color": branding.get(
            "primary_color",
            "",
        ),
        "secondary_color": branding.get(
            "secondary_color",
            "",
        ),
        "footer_text": branding.get(
            "footer_text",
            "",
        ),
        "watermark": branding.get(
            "watermark",
            "",
        ),
    }


def _print_config(
    school,
    orientation="portrait",
):
    settings = school.get(
        "settings"
    )

    if not isinstance(
        settings,
        dict,
    ):
        settings = {}

    return {
        "ready": True,
        "renderer": "android_native",
        "paper": settings.get(
            "default_report_paper",
            "A4",
        ),
        "orientation": orientation,
        "repeat_school_header": True,
        "include_generated_at": True,
        "include_footer": True,
        "signature_lines": True,
        "save_as_pdf": True,
        "share": True,
        "print_preview": True,
    }


def _print_package(
    *,
    report_type,
    title,
    school,
    columns,
    rows,
    summary,
    metadata=None,
    orientation="portrait",
):
    settings = school.get(
        "settings"
    )

    if not isinstance(
        settings,
        dict,
    ):
        settings = {}

    metadata = dict(
        metadata or {}
    )

    metadata.setdefault(
        "academic_year",
        school.get(
            "academic_year",
            "",
        ),
    )
    metadata.setdefault(
        "term",
        school.get(
            "current_term",
            "",
        ),
    )
    metadata.setdefault(
        "schema_version",
        REPORT_SCHEMA_VERSION,
    )

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "hub": "elimu",
        "report_type": report_type,
        "title": title,
        "document_code": (
            f"ELIMU-"
            f"{str(report_type).upper()}"
        ),
        "generated_at": now_utc().isoformat(),
        "paper": settings.get(
            "default_report_paper",
            "A4",
        ),
        "orientation": orientation,
        "school": _school_header(
            school
        ),
        "branding": _report_branding(
            school
        ),
        "columns": columns,
        "rows": rows,
        "summary": summary,
        "metadata": metadata,
        "print": _print_config(
            school,
            orientation=orientation,
        ),
    }



# =========================================================
# REPORT CATALOG
# =========================================================

def report_catalog(
    user_id,
):
    school = _school_document(
        user_id
    )

    reports = [
        {
            "key": "school",
            "label": "School Profile Report",
            "description": (
                "Official school identity, leadership, "
                "contact and setup summary."
            ),
            "screen": "reports-school",
            "printable": True,
            "paper": "A4",
        },
        {
            "key": "student",
            "label": "Student Report Card",
            "description": (
                "Student academic performance, competency "
                "and attendance summary."
            ),
            "screen": "reports-student",
            "printable": True,
            "paper": "A4",
            "requires": ["student_id"],
        },
        {
            "key": "class",
            "label": "Class Performance Report",
            "description": (
                "Class-wide academic performance and learner "
                "summary."
            ),
            "screen": "reports-class",
            "printable": True,
            "paper": "A4",
            "requires": ["class_name"],
        },
        {
            "key": "attendance",
            "label": "Attendance Report",
            "description": (
                "Attendance records with present, late, absent "
                "and excused totals."
            ),
            "screen": "reports-attendance",
            "printable": True,
            "paper": "A4",
        },
        {
            "key": "fees",
            "label": "Fees Report",
            "description": (
                "Fee records with amount paid and outstanding "
                "balance information."
            ),
            "screen": "reports-fees",
            "printable": True,
            "paper": "A4",
            "orientation": "landscape",
        },
        {
            "key": "events",
            "label": "Annual Events Calendar",
            "description": (
                "Printable school calendar covering annual "
                "and one-time events."
            ),
            "screen": "reports-events",
            "printable": True,
            "paper": "A4",
        },
    ]

    return {
        "hub": "elimu",
        "school_id": _school_id(
            school
        ),
        "reports": reports,
        "print_center": _print_config(
            school
        ),
        "generated_at": now_utc().isoformat(),
    }



# =========================================================
# SCHOOL REPORT
# =========================================================

def school_report(
    user_id,
):
    school = _school_document(
        user_id
    )

    school_id = str(
        school["_id"]
    )

    class_count = collection(
        CLASSES
    ).count_documents(
        {
            "school_id": school_id,
            "status": "active",
        }
    )

    student_count = collection(
        STUDENTS
    ).count_documents(
        {
            "school_id": school_id,
            "status": "active",
        }
    )

    lesson_count = collection(
        LESSONS
    ).count_documents(
        {
            "school_id": school_id,
        }
    )

    event_count = collection(
        EVENTS
    ).count_documents(
        {
            "school_id": school_id,
            "status": {
                "$ne": "cancelled"
            },
        }
    )

    return _print_package(
        report_type="school",
        title="School Profile Report",
        school=school,
        columns=[
            "Field",
            "Value",
        ],
        rows=[
            [
                "School",
                school.get(
                    "name",
                    "",
                ),
            ],
            [
                "Code",
                school.get(
                    "code",
                    "",
                ),
            ],
            [
                "Registration Number",
                school.get(
                    "registration_number",
                    "",
                ),
            ],
            [
                "School Type",
                school.get(
                    "school_type",
                    "",
                ),
            ],
            [
                "County",
                school.get(
                    "county",
                    "",
                ),
            ],
            [
                "Town",
                school.get(
                    "town",
                    "",
                ),
            ],
            [
                "Principal",
                school.get(
                    "principal_name",
                    "",
                ),
            ],
            [
                "Academic Year",
                school.get(
                    "academic_year",
                    "",
                ),
            ],
            [
                "Current Term",
                school.get(
                    "current_term",
                    "",
                ),
            ],
        ],
        summary={
            "classes": class_count,
            "students": student_count,
            "lessons": lesson_count,
            "events": event_count,
        },
    )


# =========================================================
# STUDENT REPORT CARD
# =========================================================

def student_report(
    user_id,
    student_id,
    academic_year=None,
    term=None,
):
    school = _school_document(
        user_id
    )

    student = collection(
        STUDENTS
    ).find_one(
        {
            "_id": _oid(
                student_id
            ),
            "school_id": str(
                school["_id"]
            ),
        }
    )

    if not student:
        raise APIError(
            "Student not found.",
            404,
            "student_not_found",
        )

    query = {
        "school_id": str(
            school["_id"]
        ),
        "student_id": str(
            student["_id"]
        ),
    }

    if academic_year:
        query["academic_year"] = academic_year

    if term:
        query["term"] = term

    assessment_docs = list(
        collection(
            ASSESSMENTS
        )
        .find(query)
        .sort(
            [
                ("subject", 1),
                ("created_at", -1),
            ]
        )
    )

    # Latest assessment for each subject.
    subjects = {}

    for assessment in assessment_docs:

        subject = assessment.get(
            "subject",
            "Subject",
        )

        if subject in subjects:
            continue

        percentage = assessment.get(
            "percentage"
        )

        if percentage is None:

            score = assessment.get(
                "score"
            )

            maximum = assessment.get(
                "max_score",
                100,
            )

            try:
                percentage = round(
                    (
                        float(score)
                        / float(maximum)
                    )
                    * 100,
                    2,
                )
            except (
                TypeError,
                ValueError,
                ZeroDivisionError,
            ):
                percentage = None

        subjects[subject] = {
            "subject": subject,
            "assessment": assessment.get(
                "assessment_name",
                "",
            ),
            "score": assessment.get(
                "score"
            ),
            "max_score": assessment.get(
                "max_score"
            ),
            "percentage": percentage,
            "grade": assessment.get(
                "grade",
                "",
            ),
            "competency_level": assessment.get(
                "competency_level",
                "",
            ),
            "performance_band": _performance_band(
                percentage
            ),
            "remarks": assessment.get(
                "remarks",
                "",
            ),
        }

    subject_rows = list(
        subjects.values()
    )

    percentages = [
        item["percentage"]
        for item in subject_rows
        if item["percentage"] is not None
    ]

    average = (
        round(
            sum(percentages)
            / len(percentages),
            2,
        )
        if percentages
        else None
    )

    attendance_query = {
        "school_id": str(
            school["_id"]
        ),
        "student_id": str(
            student["_id"]
        ),
    }

    attendance_docs = list(
        collection(
            ATTENDANCE
        ).find(
            attendance_query
        )
    )

    present = sum(
        1
        for item in attendance_docs
        if item.get("status")
        == "present"
    )

    late = sum(
        1
        for item in attendance_docs
        if item.get("status")
        == "late"
    )

    absent = sum(
        1
        for item in attendance_docs
        if item.get("status")
        == "absent"
    )

    total_attendance = len(
        attendance_docs
    )

    attendance_rate = (
        round(
            (
                (present + late)
                / total_attendance
            )
            * 100,
            2,
        )
        if total_attendance
        else None
    )

    title = (
        f"Student Report Card - "
        f"{student.get('full_name', '')}"
    )

    return {
        **_print_package(
            report_type="student",
            title=title,
            school=school,
            columns=[
                "Subject",
                "Assessment",
                "Score",
                "Max",
                "%",
                "Grade",
                "Competency",
                "Remarks",
            ],
            rows=[
                [
                    item["subject"],
                    item["assessment"],
                    item["score"],
                    item["max_score"],
                    item["percentage"],
                    item["grade"],
                    item["competency_level"],
                    item["remarks"],
                ]
                for item in subject_rows
            ],
            summary={
                "student": _ser(
                    student
                ),
                "subjects": len(
                    subject_rows
                ),
                "average_percentage": average,
                "performance_band": _performance_band(
                    average
                ),
                "attendance": {
                    "total": total_attendance,
                    "present": present,
                    "late": late,
                    "absent": absent,
                    "attendance_rate": attendance_rate,
                },
            },
            metadata={
                "academic_year": academic_year,
                "term": term,
            },
        ),
        "student": _ser(
            student
        ),
    }


# =========================================================
# CLASS PERFORMANCE REPORT
# =========================================================

def class_report(
    user_id,
    class_name,
    academic_year=None,
    term=None,
):
    school = _school_document(
        user_id
    )

    school_id = _school_id(
        school
    )
    class_name = _text(
        class_name
    )

    students_docs = list(
        collection(
            STUDENTS
        )
        .find(
            {
                "school_id": school_id,
                "class_name": class_name,
                "status": "active",
            }
        )
        .sort(
            "full_name",
            1,
        )
    )

    rows = []

    for student in students_docs:
        query = {
            "school_id": school_id,
            "student_id": str(
                student["_id"]
            ),
        }

        if academic_year:
            query["academic_year"] = academic_year

        if term:
            query["term"] = term

        assessments_docs = list(
            collection(
                ASSESSMENTS
            )
            .find(query)
            .sort(
                [
                    ("subject", 1),
                    ("created_at", -1),
                ]
            )
        )

        latest_by_subject = {}

        for item in assessments_docs:
            subject = _text(
                item.get(
                    "subject"
                ),
                "Subject",
            )

            if subject not in latest_by_subject:
                latest_by_subject[subject] = item

        percentages = []

        for item in latest_by_subject.values():
            percentage = item.get(
                "percentage"
            )

            if percentage is None:
                score = item.get(
                    "score"
                )
                maximum = item.get(
                    "max_score",
                    100,
                )

                try:
                    percentage = (
                        float(score)
                        / float(maximum)
                    ) * 100
                except (
                    TypeError,
                    ValueError,
                    ZeroDivisionError,
                ):
                    percentage = None

            if percentage is not None:
                percentages.append(
                    round(
                        float(
                            percentage
                        ),
                        2,
                    )
                )

        average = (
            round(
                sum(percentages)
                / len(percentages),
                2,
            )
            if percentages
            else None
        )

        rows.append(
            [
                student.get(
                    "admission_number",
                    "",
                ),
                student.get(
                    "full_name",
                    "",
                ),
                len(
                    latest_by_subject
                ),
                average,
                _performance_band(
                    average
                ),
            ]
        )

    averages = [
        row[3]
        for row in rows
        if row[3] is not None
    ]

    class_average = (
        round(
            sum(averages)
            / len(averages),
            2,
        )
        if averages
        else None
    )

    return _print_package(
        report_type="class",
        title=(
            "Class Performance Report - "
            f"{class_name}"
        ),
        school=school,
        columns=[
            "Admission No.",
            "Student",
            "Subjects Assessed",
            "Average %",
            "Performance",
        ],
        rows=rows,
        summary={
            "class_name": class_name,
            "student_count": len(
                students_docs
            ),
            "students_assessed": sum(
                1
                for row in rows
                if row[3] is not None
            ),
            "class_average": class_average,
            "performance_band": _performance_band(
                class_average
            ),
        },
        metadata={
            "academic_year": academic_year,
            "term": term,
        },
    )



# =========================================================
# ATTENDANCE REPORT
# =========================================================

def attendance_report(
    user_id,
    start_date=None,
    end_date=None,
):
    records = attendance(
        user_id,
        start_date=start_date,
        end_date=end_date,
    )

    counts = {
        "present": 0,
        "late": 0,
        "absent": 0,
        "excused": 0,
    }

    rows = []

    for record in records:

        status = record.get(
            "status"
        )

        if status in counts:
            counts[status] += 1

        rows.append(
            [
                record.get(
                    "date",
                    "",
                ),
                record.get(
                    "admission_number",
                    "",
                ),
                record.get(
                    "student_name",
                    "",
                ),
                record.get(
                    "class_name",
                    "",
                ),
                status,
                record.get(
                    "reason",
                    "",
                ),
            ]
        )

    total = sum(
        counts.values()
    )

    attendance_rate = (
        round(
            (
                (
                    counts["present"]
                    + counts["late"]
                )
                / total
            )
            * 100,
            2,
        )
        if total
        else None
    )

    school = _school_document(
        user_id
    )

    return _print_package(
        report_type="attendance",
        title="Attendance Report",
        school=school,
        columns=[
            "Date",
            "Admission No.",
            "Student",
            "Class",
            "Status",
            "Reason",
        ],
        rows=rows,
        summary={
            **counts,
            "total": total,
            "attendance_rate": attendance_rate,
        },
        metadata={
            "start_date": start_date,
            "end_date": end_date,
        },
    )


# =========================================================
# FEES REPORT
# =========================================================

def fees_report(
    user_id,
    status=None,
):
    records = student_fees(
        user_id,
        status=status,
    )

    total_amount = 0.0
    total_paid = 0.0
    total_balance = 0.0
    status_counts = {}
    rows = []

    for record in records:
        amount = _safe_float(
            record.get(
                "amount"
            ),
            0.0,
        )

        amount_paid = _safe_float(
            record.get(
                "amount_paid"
            ),
            0.0,
        )

        balance = record.get(
            "balance"
        )

        if balance is None:
            balance = max(
                amount - amount_paid,
                0.0,
            )
        else:
            balance = max(
                _safe_float(
                    balance,
                    0.0,
                ),
                0.0,
            )

        total_amount += amount
        total_paid += amount_paid
        total_balance += balance

        current_status = _lower(
            record.get(
                "status"
            ),
            "pending",
        )

        status_counts[
            current_status
        ] = (
            status_counts.get(
                current_status,
                0,
            )
            + 1
        )

        rows.append(
            [
                record.get(
                    "student_name",
                    record.get(
                        "student_id",
                        record.get(
                            "student_user_id",
                            "",
                        ),
                    ),
                ),
                record.get(
                    "admission_number",
                    "",
                ),
                record.get(
                    "class_name",
                    "",
                ),
                record.get(
                    "description",
                    "",
                ),
                amount,
                amount_paid,
                balance,
                record.get(
                    "currency",
                    DEFAULT_CURRENCY,
                ),
                record.get(
                    "term",
                    "",
                ),
                record.get(
                    "academic_year",
                    "",
                ),
                current_status,
            ]
        )

    school = _school_document(
        user_id
    )

    return _print_package(
        report_type="fees",
        title="School Fees Report",
        school=school,
        columns=[
            "Student",
            "Admission No.",
            "Class",
            "Description",
            "Amount",
            "Paid",
            "Balance",
            "Currency",
            "Term",
            "Academic Year",
            "Status",
        ],
        rows=rows,
        summary={
            "records": len(
                records
            ),
            "total_amount": round(
                total_amount,
                2,
            ),
            "total_paid": round(
                total_paid,
                2,
            ),
            "total_balance": round(
                total_balance,
                2,
            ),
            "status_counts": status_counts,
        },
        metadata={
            "status": status,
        },
        orientation="landscape",
    )



# =========================================================
# EVENTS REPORT
# =========================================================

def events_report(
    user_id,
    year=None,
):
    school = _school_document(
        user_id
    )

    records = events(
        user_id,
        year=year,
    )

    rows = []

    for item in records:
        recurrence = item.get(
            "recurrence"
        )

        if isinstance(
            recurrence,
            dict,
        ):
            recurrence_type = recurrence.get(
                "type",
                "annual" if item.get("is_annual") else "none",
            )
        else:
            recurrence_type = (
                "annual"
                if item.get("is_annual")
                else "none"
            )

        rows.append(
            [
                item.get(
                    "start_date",
                    "",
                ),
                item.get(
                    "end_date",
                    "",
                ),
                item.get(
                    "title",
                    "",
                ),
                item.get(
                    "event_type",
                    "",
                ),
                item.get(
                    "location",
                    "",
                ),
                recurrence_type,
                item.get(
                    "status",
                    "",
                ),
            ]
        )

    return _print_package(
        report_type="events",
        title="School Annual Events Calendar",
        school=school,
        columns=[
            "Start",
            "End",
            "Event",
            "Type",
            "Location",
            "Recurrence",
            "Status",
        ],
        rows=rows,
        summary={
            "events": len(
                records
            ),
            "annual_events": sum(
                1
                for item in records
                if item.get(
                    "is_annual"
                )
                or (
                    isinstance(
                        item.get(
                            "recurrence"
                        ),
                        dict,
                    )
                    and item.get(
                        "recurrence",
                        {},
                    ).get(
                        "type"
                    ) == "annual"
                )
            ),
            "scheduled_events": sum(
                1
                for item in records
                if item.get(
                    "status"
                ) == "scheduled"
            ),
            "completed_events": sum(
                1
                for item in records
                if item.get(
                    "status"
                ) == "completed"
            ),
        },
        metadata={
            "year": year,
        },
    )



# =========================================================
# CALENDAR / PRINT CENTER / APK BOOTSTRAP
# =========================================================

def calendar(
    user_id,
    year=None,
):
    """Return a mobile-friendly annual school calendar contract."""
    school = _school_document(
        user_id
    )

    if year is None:
        configured_year = (
            school.get("calendar_year")
            or school.get("academic_year")
            or str(
                now_utc().year
            )
        )
        year = (
            _text(
                configured_year
            )[:4]
            or str(
                now_utc().year
            )
        )
    else:
        year = _text(
            year
        )

    records = events(
        user_id,
        year=year,
    )

    months = defaultdict(list)

    for event in records:
        start = _text(
            event.get(
                "start_date"
            )
        )
        month = (
            start[5:7]
            if len(start) >= 7
            else "00"
        )
        months[month].append(
            event
        )

    month_items = []

    for month_number in range(1, 13):
        month_key = f"{month_number:02d}"
        month_events = months.get(
            month_key,
            [],
        )

        month_items.append(
            {
                "month": month_number,
                "key": month_key,
                "events": month_events,
                "count": len(
                    month_events
                ),
            }
        )

    return {
        "hub": "elimu",
        "school": _school_header(
            school
        ),
        "year": year,
        "academic_year": school.get(
            "academic_year",
            "",
        ),
        "current_term": school.get(
            "current_term",
            "",
        ),
        "events": records,
        "months": month_items,
        "summary": {
            "total": len(
                records
            ),
            "annual": sum(
                1
                for event in records
                if event.get(
                    "is_annual"
                )
            ),
            "scheduled": sum(
                1
                for event in records
                if event.get(
                    "status"
                ) == "scheduled"
            ),
            "completed": sum(
                1
                for event in records
                if event.get(
                    "status"
                ) == "completed"
            ),
        },
        "print": _print_config(
            school
        ),
    }


def print_report(
    user_id,
    report_type,
    *,
    student_id=None,
    class_name=None,
    academic_year=None,
    term=None,
    start_date=None,
    end_date=None,
    status=None,
    year=None,
):
    """Single print-center dispatcher shared by web and Android clients."""
    key = _lower(
        report_type
    )

    dispatch = {
        "school": lambda: school_report(
            user_id
        ),
        "student": lambda: student_report(
            user_id,
            student_id,
            academic_year=academic_year,
            term=term,
        ),
        "class": lambda: class_report(
            user_id,
            class_name,
            academic_year=academic_year,
            term=term,
        ),
        "attendance": lambda: attendance_report(
            user_id,
            start_date=start_date,
            end_date=end_date,
        ),
        "fees": lambda: fees_report(
            user_id,
            status=status,
        ),
        "events": lambda: events_report(
            user_id,
            year=year,
        ),
        "annual_events": lambda: events_report(
            user_id,
            year=year,
        ),
    }

    if key not in dispatch:
        raise APIError(
            "Unsupported report type.",
            404,
            "report_not_found",
        )

    if key == "student" and not student_id:
        raise APIError(
            "student_id is required for a student report.",
            422,
            "validation_error",
        )

    if key == "class" and not class_name:
        raise APIError(
            "class_name is required for a class report.",
            422,
            "validation_error",
        )

    package = dispatch[
        key
    ]()

    return {
        **package,
        "print_center": {
            "available": True,
            "native_android": True,
            "save_as_pdf": True,
            "share": True,
        },
    }


def hub_bootstrap(
    user_id,
):
    """One-call startup contract for Android/Web Elimu navigation."""
    access_state = access(
        user_id
    )

    if not access_state[
        "allowed"
    ]:
        return {
            "hub": "elimu",
            "version": ELIMU_VERSION,
            "access": access_state,
            "redirect": access_state.get(
                "redirect"
            ),
            "school": None,
            "profile": None,
            "modules": [],
            "quick_actions": [],
            "metrics": {},
            "upcoming_events": [],
            "reports": [],
            "print_center": {
                "available": False,
                "reason": "school_required",
                "native_android": True,
            },
        }

    dashboard_data = dashboard(
        user_id
    )
    school = _school_document(
        user_id
    )

    modules = [
        {
            "key": "dashboard",
            "label": "School Dashboard",
            "screen": "elimu-dashboard",
            "enabled": True,
        },
        {
            "key": "students",
            "label": "Students",
            "screen": "elimu-students",
            "enabled": True,
        },
        {
            "key": "classes",
            "label": "Classes",
            "screen": "elimu-classes",
            "enabled": True,
        },
        {
            "key": "attendance",
            "label": "Attendance",
            "screen": "elimu-attendance",
            "enabled": True,
        },
        {
            "key": "assessments",
            "label": "Assessments",
            "screen": "elimu-assessments",
            "enabled": True,
        },
        {
            "key": "lessons",
            "label": "Lessons",
            "screen": "elimu-lessons",
            "enabled": True,
        },
        {
            "key": "assignments",
            "label": "Assignments",
            "screen": "elimu-assignments",
            "enabled": True,
        },
        {
            "key": "fees",
            "label": "Fees",
            "screen": "elimu-fees",
            "enabled": True,
        },
        {
            "key": "cbc",
            "label": "CBC Projects",
            "screen": "elimu-cbc",
            "enabled": True,
        },
        {
            "key": "calendar",
            "label": "Annual Calendar",
            "screen": "elimu-calendar",
            "enabled": True,
        },
        {
            "key": "reports",
            "label": "Report Center",
            "screen": "elimu-reports",
            "enabled": True,
        },
        {
            "key": "print",
            "label": "Print Center",
            "screen": "elimu-print-center",
            "enabled": True,
        },
    ]

    quick_actions = [
        {
            "key": "add_student",
            "label": "Add Student",
            "screen": "elimu-students-create",
            "icon": "user-plus",
        },
        {
            "key": "attendance",
            "label": "Mark Attendance",
            "screen": "elimu-attendance",
            "icon": "calendar-check",
        },
        {
            "key": "assessment",
            "label": "Record Assessment",
            "screen": "elimu-assessments-create",
            "icon": "graduation-cap",
        },
        {
            "key": "event",
            "label": "Add Event",
            "screen": "elimu-events-create",
            "icon": "calendar-plus",
        },
        {
            "key": "report",
            "label": "Print Report",
            "screen": "elimu-print-center",
            "icon": "printer",
        },
    ]

    return {
        "hub": "elimu",
        "version": ELIMU_VERSION,
        "access": {
            **dashboard_data.get(
                "access",
                {}
            ),
            "allowed": True,
            "has_school": True,
        },
        "redirect": None,
        "school": _ser(
            school
        ),
        "profile": dashboard_data.get(
            "profile"
        ),
        "modules": modules,
        "quick_actions": quick_actions,
        "metrics": dashboard_data.get(
            "metrics",
            {},
        ),
        "upcoming_events": dashboard_data.get(
            "upcoming_events",
            [],
        ),
        "recent": dashboard_data.get(
            "recent",
            {},
        ),
        "reports": report_catalog(
            user_id
        ).get(
            "reports",
            [],
        ),
        "print_center": dashboard_data.get(
            "print_center",
            _print_config(
                school
            ),
        ),
    }


# =========================================================
# DASHBOARD
# =========================================================

# =========================================================
# DASHBOARD
# =========================================================

def dashboard(
    user_id,
):
    school = _school_document(
        user_id
    )

    school_id = _school_id(
        school
    )

    classes_count = collection(
        CLASSES
    ).count_documents(
        {
            "school_id": school_id,
            "$or": [
                {"status": "active"},
                {"status": {"$exists": False}},
                {"status": None},
            ],
        }
    )

    students_count = collection(
        STUDENTS
    ).count_documents(
        {
            "school_id": school_id,
            "status": "active",
        }
    )

    lessons_count = collection(
        LESSONS
    ).count_documents(
        {
            "school_id": school_id,
        }
    )

    assignments_count = collection(
        ASSIGNMENTS
    ).count_documents(
        {
            "school_id": school_id,
        }
    )

    events_count = collection(
        EVENTS
    ).count_documents(
        {
            "school_id": school_id,
            "status": {
                "$ne": "cancelled"
            },
        }
    )

    pending_fees = collection(
        FEES
    ).count_documents(
        {
            "school_id": school_id,
            "status": {
                "$in": [
                    "pending",
                    "partial",
                    "overdue",
                ]
            },
        }
    )

    recent_events = list(
        collection(
            EVENTS
        )
        .find(
            {
                "school_id": school_id,
                "status": {
                    "$ne": "cancelled"
                },
            }
        )
        .sort(
            "start_date",
            1,
        )
        .limit(5)
    )

    recent_assignments = list(
        collection(
            ASSIGNMENTS
        )
        .find(
            {
                "school_id": school_id
            }
        )
        .sort(
            "created_at",
            -1,
        )
        .limit(6)
    )

    profile = collection(
        PROFILES
    ).find_one(
        {
            "user_id": str(
                user_id
            )
        }
    )

    upcoming_events = _next_events(
        school_id,
        limit=5,
    )

    return {
        "hub": "elimu",
        "version": ELIMU_VERSION,
        "access": {
            "allowed": True,
            "has_school": True,
            "school_id": school_id,
        },
        "school": _ser(
            school
        ),
        "profile": _ser(
            profile
        ),
        "modules": {
            "students": True,
            "classes": True,
            "attendance": True,
            "assessments": True,
            "lessons": True,
            "assignments": True,
            "fees": True,
            "cbc": True,
            "events": True,
            "reports": True,
            "print_center": True,
        },
        "metrics": {
            "classes": classes_count,
            "students": students_count,
            "lessons": lessons_count,
            "assignments": assignments_count,
            "events": events_count,
            "pending_fees": pending_fees,
        },
        "upcoming_events": upcoming_events,
        "recent": {
            "events": _many(
                recent_events
            ),
            "assignments": _many(
                recent_assignments
            ),
        },
        "quick_actions": [
            "add_student",
            "attendance",
            "assessment",
            "event",
            "report",
        ],
        "print_center": _print_config(
            school
        ),
    }



# =========================================================
# SCHOOL ESTABLISHMENT / ACADEMIC STRUCTURE
# =========================================================

def _school_document_for_setup(user_id, *, require_configuration_role=False):
    """Resolve a verified school for an active member, optionally enforcing setup authority."""
    school = school_verification.require_accessible_school(user_id)
    if require_configuration_role:
        school_id = str(school.get("_id") or "")
        is_owner = str(school.get("owner_user_id") or "") == str(user_id)
        principal_member = collection("jumuiya_elimu_school_members").find_one({
            "school_id": school_id,
            "user_id": str(user_id),
            "role": "principal",
            "status": "active",
        })
        if not is_owner and not principal_member:
            raise APIError(
                "Only the school owner or appointed Principal can configure the academic structure.",
                403,
                "school_setup_forbidden",
            )
    return school


def require_school_setup_access(user_id):
    """Narrow setup boundary: verified school owner or appointed Principal only."""
    return _school_document_for_setup(user_id, require_configuration_role=True)

def require_school_academic_setup(user_id):
    """Block dependent academic writes until the school is properly established."""
    status = school_setup_status(user_id)
    if not status.get("complete"):
        raise APIError(
            "Complete school establishment before adding learners or recording assessments. Confirm the Principal appointment, select the school sections, then configure streams and courses or subjects for each level.",
            409,
            "academic_structure_required",
        )
    return status


def _normalized_class_value(value):
    return " ".join(str(value or "").strip().casefold().split())


def _exact_class_match_for_student(student, class_documents):
    """Return a class only when the learner's existing class/stream is unambiguous."""
    class_name = _normalized_class_value(student.get("class_name"))
    if not class_name:
        return None
    candidates = [
        item for item in class_documents
        if class_name in {
            _normalized_class_value(item.get("name")),
            _normalized_class_value(item.get("level")),
            _normalized_class_value(item.get("class_name")),
        }
    ]
    student_stream = _normalized_class_value(student.get("stream"))
    if student_stream:
        candidates = [
            item for item in candidates
            if _normalized_class_value(item.get("stream")) == student_stream
        ]
    if len(candidates) != 1:
        return None
    return candidates[0]


def _reconcile_learners_to_classes(school_id):
    """Link learners only on an exact, unique class/stream match; never guess."""
    class_documents = list(collection(CLASSES).find({
        "school_id": school_id,
        "$or": [
            {"status": "active"},
            {"status": {"$exists": False}},
            {"status": None},
        ],
    }))
    unlinked_query = {
        "school_id": school_id,
        "status": "active",
        "$or": [
            {"class_id": {"$exists": False}},
            {"class_id": None},
            {"class_id": ""},
        ],
    }
    candidates = list(collection(STUDENTS).find(unlinked_query).limit(5000))
    linked = 0
    for student in candidates:
        matched_class = _exact_class_match_for_student(student, class_documents)
        if not matched_class:
            continue
        result = collection(STUDENTS).update_one(
            {
                "_id": student["_id"],
                "school_id": school_id,
                "$or": [
                    {"class_id": {"$exists": False}},
                    {"class_id": None},
                    {"class_id": ""},
                ],
            },
            {
                "$set": {
                    "class_id": str(matched_class.get("_id") or matched_class.get("class_id") or ""),
                    "updated_at": now_utc(),
                }
            },
        )
        if result.modified_count:
            linked += 1
    remaining = collection(STUDENTS).count_documents(unlinked_query)
    return {
        "candidates_reviewed": len(candidates),
        "linked_by_exact_match": linked,
        "needs_manual_review": remaining,
    }


def school_setup_status(user_id):
    school = _school_document_for_setup(user_id)
    school_id = str(school["_id"])
    school_id_values = [school_id]
    if ObjectId.is_valid(school_id):
        school_id_values.append(ObjectId(school_id))
    setup = school.get("academic_setup") or {}
    levels = setup.get("levels") if isinstance(setup.get("levels"), list) else []
    streams = setup.get("streams_by_level") if isinstance(setup.get("streams_by_level"), dict) else {}
    courses = setup.get("courses_by_level") if isinstance(setup.get("courses_by_level"), dict) else {}
    principal_member = collection("jumuiya_elimu_school_members").find_one({
        "school_id": {"$in": school_id_values},
        "role": "principal",
        "status": "active",
    })
    principal_invitation = collection("jumuiya_elimu_staff_invitations").find_one({
        "school_id": {"$in": school_id_values},
        "role": "principal",
        "status": {"$in": ["invited", "pending"]},
    })
    principal_invited = bool(principal_member or principal_invitation)
    complete = bool(levels) and all(
        isinstance(streams.get(level), list) and streams.get(level)
        and isinstance(courses.get(level), list) and courses.get(level)
        for level in levels
    )
    return {
        "school_id": school_id,
        "school_name": school.get("name") or "",
        "school_type": setup.get("school_type") or "custom",
        "academic_setup": {
            "sections": setup.get("sections") or [],
            "school_type": setup.get("school_type") or "custom",
            "pathways": setup.get("pathways") or [],
            "levels": levels,
            "streams_by_level": streams,
            "courses_by_level": courses,
            "academic_year": setup.get("academic_year") or "",
        },
        "catalog": school_setup_catalog(),
        "class_stream_records": collection(CLASSES).count_documents({
            "school_id": school_id,
            "$or": [
                {"status": "active"},
                {"status": {"$exists": False}},
                {"status": None},
            ],
        }),
        "learner_reconciliation": {
            "total_learners": collection(STUDENTS).count_documents({"school_id": school_id}),
            "learners_without_class": collection(STUDENTS).count_documents({
                "school_id": school_id,
                "$or": [
                    {"class_id": {"$exists": False}},
                    {"class_id": None},
                    {"class_id": ""},
                ],
            }),
            "learners_without_class_name": collection(STUDENTS).count_documents({
                "school_id": school_id,
                "$or": [
                    {"class_name": {"$exists": False}},
                    {"class_name": None},
                    {"class_name": ""},
                ],
            }),
        },
        "principal_invited": principal_invited,
        "current_user_is_principal": bool(
            collection("jumuiya_elimu_school_members").find_one({
                "school_id": {"$in": school_id_values},
                "user_id": str(user_id),
                "role": "principal",
                "status": "active",
            })
        ),
        "complete": complete and principal_invited,
        "next_step": (
            "principal_invitation" if not principal_invited
            else "academic_structure" if not complete
            else "staff_and_learners"
        ),
    }


def save_school_academic_setup(user_id, data):
    school = _school_document_for_setup(user_id, require_configuration_role=True)
    school_id = str(school["_id"])
    school_id_values = [school_id]
    if ObjectId.is_valid(school_id):
        school_id_values.append(ObjectId(school_id))
    is_owner = str(school.get("owner_user_id") or "") == str(user_id)
    principal_member = collection("jumuiya_elimu_school_members").find_one({
        "school_id": {"$in": school_id_values},
        "user_id": str(user_id),
        "role": "principal",
        "status": "active",
    })
    if not is_owner and not principal_member:
        raise APIError(
            "Only the school owner or appointed Principal can configure the academic structure.",
            403,
            "school_setup_forbidden",
        )
    principal_invited = collection("jumuiya_elimu_school_members").find_one({
        "school_id": {"$in": school_id_values},
        "role": "principal",
        "status": "active",
    }) or collection("jumuiya_elimu_staff_invitations").find_one({
        "school_id": {"$in": school_id_values},
        "role": "principal",
        "status": {"$in": ["invited", "pending"]},
    })
    if not principal_invited:
        raise APIError(
            "Appoint or invite the school Principal before configuring classes, streams and courses.",
            409,
            "principal_invitation_required",
        )
    now = now_utc()

    # Create one class-stream record for every configured stream. This is
    # idempotent and never changes or deletes existing learner records.
    created_classes = 0
    for level in data["levels"]:
        for stream in data["streams_by_level"][level]:
            existing = collection(CLASSES).find_one({
                "school_id": school_id,
                "name": level,
                "stream": stream,
                "status": {"$nin": ["archived", "deleted", "inactive"]},
            })
            if existing:
                continue
            document = class_document(school["_id"], {
                "name": level,
                "level": level,
                "stream": stream,
                "academic_year": data.get("academic_year") or school.get("academic_year") or "",
                "status": "active",
            })
            collection(CLASSES).insert_one(document)
            created_classes += 1

    setup = {
        "sections": data.get("sections") or [],
        "school_type": data.get("school_type") or "custom",
        "pathways": data.get("pathways") or [],
        "levels": data["levels"],
        "streams_by_level": data["streams_by_level"],
        "courses_by_level": data["courses_by_level"],
        "academic_year": data.get("academic_year") or school.get("academic_year") or "",
        "configured_by": str(user_id),
        "configured_at": now,
        "version": 2,
    }
    collection(SCHOOLS).update_one(
        {"_id": school["_id"]},
        {"$set": {"academic_setup": setup, "updated_at": now}},
    )
    log_action(
        user_id,
        "elimu.school.academic_structure_configured",
        "school",
        school["_id"],
        {
            "sections": setup["sections"],
            "school_type": setup["school_type"],
            "levels": len(data["levels"]),
            "streams": sum(len(items) for items in data["streams_by_level"].values()),
            "courses": sum(len(items) for items in data["courses_by_level"].values()),
            "class_stream_records_created": created_classes,
        },
    )
    reconciliation = _reconcile_learners_to_classes(school_id)
    return {
        **school_setup_status(user_id),
        "created_class_stream_records": created_classes,
        "learner_reconciliation_result": reconciliation,
    }
