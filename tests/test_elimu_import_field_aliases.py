from backend.jumuiya.elimu.sync.field_aliases import (
    apply_known_field_aliases,
    suggest_field_mappings,
)
from backend.jumuiya.elimu.sync.importer import normalize_record


def test_student_headers_map_common_school_variants_to_canonical_fields():
    source = {
        "ADM NO": "JA-001",
        "Learner Name": "Amina Njeri",
        "Sex": "Female",
        "DOB": "2014-03-12",
        "Grade": "Grade 4",
        "Stream Name": "East",
        "DATE OF ENROLMENT": "2021-01-11",
        "Guardian Phone": "0712345678",
    }

    normalized = normalize_record(source, entity_type="students")

    assert normalized["admission_number"] == "JA-001"
    assert normalized["full_name"] == "Amina Njeri"
    assert normalized["gender"] == "Female"
    assert normalized["date_of_birth"].isoformat() == "2014-03-12"
    assert normalized["class_name"] == "Grade 4"
    assert normalized["stream"] == "East"
    assert normalized["enrollment_date"].isoformat() == "2021-01-11"
    assert normalized["guardian_phone"] == "0712345678"


def test_canonical_student_fields_take_precedence_over_aliases():
    normalized = normalize_record(
        {
            "full_name": "Canonical Name",
            "Learner Name": "Alias Name",
            "ADM NO": "JA-002",
        },
        entity_type="students",
    )

    assert normalized["full_name"] == "Canonical Name"
    assert normalized["admission_number"] == "JA-002"
    assert "Learner Name" not in normalized


def test_ambiguous_duplicate_aliases_are_rejected_instead_of_overwritten():
    try:
        apply_known_field_aliases(
            "students",
            {"Learner Name": "First Name", "Pupil Name": "Second Name"},
        )
    except ValueError as exc:
        assert "Multiple source columns" in str(exc)
    else:
        raise AssertionError("Conflicting source columns must not be silently merged.")


def test_ambiguous_completion_and_generic_contact_headings_remain_unmapped():
    suggestions = suggest_field_mappings(
        "students",
        ["DATE OF COMPLETION", "Parent Contact", "Student Photo", "ADM NO"],
    )

    assert suggestions == {"ADM NO": "admission_number"}


def test_duplicate_alias_headers_are_not_suggested_as_a_single_field():
    suggestions = suggest_field_mappings(
        "students",
        ["Learner Name", "Pupil Name", "ADM NO"],
    )

    assert suggestions == {"ADM NO": "admission_number"}



def test_assessment_headers_map_common_school_marks_exports():
    source = {
        "ADM NO": "JA-001",
        "Exam Name": "Term 1 Mathematics",
        "Learning Area": "Mathematics",
        "Exam Type": "End of Term",
        "Academic Year": "2027",
        "Term Name": "Term 1",
        "Exam Date": "2027-03-20",
        "Marks Obtained": 78,
        "Total Marks": 100,
        "Teacher Remarks": "Good progress",
    }

    normalized = normalize_record(source, entity_type="assessments")

    assert normalized["admission_number"] == "JA-001"
    assert normalized["assessment_name"] == "Term 1 Mathematics"
    assert normalized["subject"] == "Mathematics"
    assert normalized["assessment_type"] == "End of Term"
    assert normalized["academic_year"] == 2027
    assert normalized["term"] == "Term 1"
    assert normalized["assessment_date"].isoformat() == "2027-03-20"
    assert normalized["score"] == 78
    assert normalized["max_score"] == 100
    assert normalized["remarks"] == "Good progress"


def test_assessment_canonical_fields_take_precedence_over_aliases():
    normalized = normalize_record(
        {
            "score": 74,
            "Marks Obtained": 68,
            "assessment_name": "Canonical assessment",
            "Exam Name": "Alias assessment",
        },
        entity_type="assessments",
    )

    assert normalized["score"] == 74
    assert normalized["assessment_name"] == "Canonical assessment"
    assert "Marks Obtained" not in normalized
    assert "Exam Name" not in normalized


def test_conflicting_assessment_mark_columns_are_rejected():
    try:
        apply_known_field_aliases(
            "assessments",
            {"Marks Obtained": 72, "Score Obtained": 81},
        )
    except ValueError as exc:
        assert "Multiple source columns" in str(exc)
    else:
        raise AssertionError("Conflicting marks columns must not be silently merged.")


def test_ambiguous_assessment_headers_remain_unmapped():
    suggestions = suggest_field_mappings(
        "assessments",
        ["Total", "Result", "Position", "Marks Obtained", "Maximum Score"],
    )

    assert suggestions == {
        "Marks Obtained": "score",
        "Maximum Score": "max_score",
    }


def test_assessment_academic_year_is_normalized_to_string():
    normalized = normalize_record(
        {
            "Academic Year": 2027,
            "Exam Name": "Term 1 Mathematics",
            "Marks Obtained": 78,
        },
        entity_type="assessments",
    )

    assert normalized["academic_year"] == "2027"
    assert isinstance(normalized["academic_year"], str)


def test_assessment_academic_year_string_is_preserved():
    normalized = normalize_record(
        {
            "academic_year": "2026/2027",
            "score": 78,
        },
        entity_type="assessments",
    )

    assert normalized["academic_year"] == "2026/2027"
