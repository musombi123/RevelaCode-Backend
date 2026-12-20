"""Conservative header aliases for importing existing school records.

Aliases are entity-specific and intentionally conservative. Unknown or
semantically ambiguous headings remain untouched for explicit mapping.
"""
from __future__ import annotations

import re
from typing import Any, Mapping


def _header_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


STUDENT_FIELD_ALIASES: dict[str, str] = {
    # Admission / learner identifiers.
    "admno": "admission_number",
    "admissionno": "admission_number",
    "admissionnumber": "admission_number",
    "admissionnum": "admission_number",
    "admissionid": "admission_number",
    "learneradmissionnumber": "admission_number",
    "studentcode": "student_code",
    "studentid": "student_code",
    "learnerid": "student_code",
    # Names.
    "fullname": "full_name",
    "studentname": "full_name",
    "learnername": "full_name",
    "pupilname": "full_name",
    "nameofstudent": "full_name",
    "nameoflearner": "full_name",
    # Demographics.
    "sex": "gender",
    "dob": "date_of_birth",
    "birthdate": "date_of_birth",
    "dateofbirth": "date_of_birth",
    # Placement.
    "class": "class_name",
    "classname": "class_name",
    "grade": "class_name",
    "gradelevel": "class_name",
    "streamname": "stream",
    "classstream": "stream",
    # Enrolment.
    "dateofenrolment": "enrollment_date",
    "dateofenrollment": "enrollment_date",
    "enrolmentdate": "enrollment_date",
    "enrollmentdate": "enrollment_date",
    "dateofadmission": "enrollment_date",
    "admissiondate": "enrollment_date",
    # Guardian fields are mapped only when the heading is explicit.
    "parentname": "guardian_name",
    "guardianname": "guardian_name",
    "parentguardianname": "guardian_name",
    "guardianphone": "guardian_phone",
    "parentphone": "guardian_phone",
    "guardianmobilenumber": "guardian_phone",
    "parentmobilenumber": "guardian_phone",
    "guardianemail": "guardian_email",
    "parentemail": "guardian_email",
    # Location / lifecycle.
    "county": "county",
    "town": "town",
    "address": "address",
    "studentstatus": "status",
    "enrolmentstatus": "status",
    "enrollmentstatus": "status",
}

ASSESSMENT_FIELD_ALIASES: dict[str, str] = {
    # Learner identity. Admission number is preferred for spreadsheet imports;
    # the authenticated sync layer resolves it to the school's student record.
    "admno": "admission_number",
    "admissionno": "admission_number",
    "admissionnumber": "admission_number",
    "studentadmissionnumber": "admission_number",
    "learneradmissionnumber": "admission_number",
    # Assessment identity and academic context.
    "assessmentname": "assessment_name",
    "examname": "assessment_name",
    "testname": "assessment_name",
    "assessmenttitle": "assessment_name",
    "assessmenttype": "assessment_type",
    "examtype": "assessment_type",
    "subjectname": "subject",
    "learningarea": "subject",
    "learningareaname": "subject",
    "academicyear": "academic_year",
    "schoolyear": "academic_year",
    "termname": "term",
    "assessmentterm": "term",
    "examdate": "assessment_date",
    "assessmentdate": "assessment_date",
    "dateofassessment": "assessment_date",
    # Marks. Keep "total" and other ambiguous headings unmapped.
    "mark": "score",
    "marks": "score",
    "marksscored": "score",
    "marksobtained": "score",
    "score": "score",
    "scoreobtained": "score",
    "rawscore": "score",
    "maxmarks": "max_score",
    "maximum marks": "max_score",
    "maximumscore": "max_score",
    "maxscore": "max_score",
    "totalmarks": "max_score",
    "totalpossiblemarks": "max_score",
    "outof": "max_score",
    "percentage": "percentage",
    "grade": "grade",
    "performancelevel": "competency_level",
    "competencylevel": "competency_level",
    "remarks": "remarks",
    "teacherremarks": "remarks",
}

ENTITY_FIELD_ALIASES: dict[str, dict[str, str]] = {
    "students": STUDENT_FIELD_ALIASES,
    "assessments": ASSESSMENT_FIELD_ALIASES,
}


def suggest_field_mappings(entity_type: str, headers: list[str]) -> dict[str, str]:
    """Return high-confidence source-header to canonical-field suggestions."""
    aliases = ENTITY_FIELD_ALIASES.get(str(entity_type or "").casefold(), {})
    suggestions: dict[str, str] = {}
    claimed: dict[str, str] = {}
    for header in headers:
        target = aliases.get(_header_key(header))
        if not target:
            continue
        previous = claimed.get(target)
        if previous and previous != header:
            # Do not make a lossy choice where two source columns claim one field.
            suggestions.pop(previous, None)
            continue
        suggestions[header] = target
        claimed[target] = header
    return suggestions


def apply_known_field_aliases(entity_type: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Map recognized aliases while preserving unknown columns for review."""
    aliases = ENTITY_FIELD_ALIASES.get(str(entity_type or "").casefold())
    if not aliases:
        return dict(record)

    result = dict(record)
    canonical_fields = set(result)
    candidates: dict[str, list[tuple[str, Any]]] = {}
    for source_name, value in record.items():
        target = aliases.get(_header_key(source_name))
        if not target or source_name == target:
            continue
        if target in canonical_fields:
            # The canonical value wins; discard its redundant alias.
            result.pop(source_name, None)
            continue
        candidates.setdefault(target, []).append((source_name, value))

    for target, entries in candidates.items():
        distinct_values = {repr(value) for _, value in entries}
        if len(distinct_values) > 1:
            names = ", ".join(name for name, _ in entries)
            raise ValueError(
                f"Multiple source columns ({names}) map to '{target}'. "
                "Choose one column or provide an explicit mapping."
            )
        result[target] = entries[0][1]
        for source_name, _ in entries:
            result.pop(source_name, None)

    return result
