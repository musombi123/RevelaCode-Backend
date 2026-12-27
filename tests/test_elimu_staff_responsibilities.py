from backend.jumuiya.elimu.permissions import (
    RESPONSIBILITY_DEPUTY_PRINCIPAL,
    RESPONSIBILITY_DIRECTOR_OF_STUDIES,
    RESPONSIBILITY_REGISTRAR,
    effective_permissions,
    has_permission,
    normalize_responsibilities,
    role_label,
    membership_view,
    can_manage_institutional_billing,
    ROLE_OWNER,
    ROLE_PRINCIPAL,
)
from backend.jumuiya.elimu.staff.models import membership_doc
from backend.jumuiya.elimu.staff.schemas import invite_payload


def test_registrar_role_label_recognizes_director_of_studies_as_common_title():
    assert role_label("registrar") == "Registrar / Director of Studies"


def test_membership_view_includes_duty_permissions_and_staff_appointments():
    view = membership_view({
        "role": "teacher",
        "status": "active",
        "school_id": "school-1",
        "user_id": "staff-1",
        "responsibilities": [RESPONSIBILITY_DIRECTOR_OF_STUDIES],
        "is_teaching_staff": True,
    })

    assert "teacher_assignments.manage" in view["permissions"]
    assert "cbc.update" in view["permissions"]
    assert view["responsibilities"] == [RESPONSIBILITY_DIRECTOR_OF_STUDIES]
    assert view["is_teaching_staff"] is True


def test_teacher_can_hold_registrar_duty_without_becoming_a_registrar_membership():
    member = {
        "role": "teacher",
        "status": "active",
        "responsibilities": [RESPONSIBILITY_REGISTRAR],
        "permissions": [],
    }

    assert has_permission(member, "assessments.create")
    assert has_permission(member, "students.create")
    assert has_permission(member, "examinations.authorize")
    assert has_permission(member, "examinations.print")
    assert not has_permission(member, "fees.view")
    assert not has_permission(member, "staff.invite")
    assert not has_permission(member, "school.update")
    assert not has_permission(member, "classes.delete")
    assert not has_permission(member, "sync.resolve")


def test_registrar_with_teaching_appointment_gets_both_bounded_permission_sets():
    permissions = effective_permissions(
        "registrar",
        responsibilities=[],
        is_teaching_staff=True,
    )

    assert "students.create" in permissions
    assert "assessments.create" in permissions
    assert "examinations.authorize" in permissions
    assert "examinations.print" in permissions
    assert "fees.view" not in permissions


def test_director_of_studies_has_academic_supervision_but_not_finance_or_final_exam_authority():
    permissions = effective_permissions(
        "teacher",
        responsibilities=[RESPONSIBILITY_DIRECTOR_OF_STUDIES],
    )

    assert "teacher_assignments.manage" in permissions
    assert "cbc.update" in permissions
    assert "examinations.moderate" in permissions
    assert "fees.view" not in permissions
    assert "examinations.authorize" not in permissions
    assert "examinations.print" not in permissions


def test_deputy_principal_responsibility_is_not_principal_or_owner_access():
    permissions = effective_permissions(
        "teacher",
        responsibilities=[RESPONSIBILITY_DEPUTY_PRINCIPAL],
    )

    assert "students.update" in permissions
    assert "examinations.coordinate" in permissions
    assert "school.settings" not in permissions
    assert "staff.invite" not in permissions
    assert "fees.view" not in permissions
    assert "examinations.authorize" not in permissions
    assert "examinations.print" not in permissions


def test_responsibility_normalization_deduplicates_and_rejects_unknown_values():
    assert normalize_responsibilities([
        RESPONSIBILITY_REGISTRAR,
        RESPONSIBILITY_REGISTRAR,
    ]) == [RESPONSIBILITY_REGISTRAR]

    try:
        normalize_responsibilities(["superuser"])
    except ValueError as exc:
        assert "Unknown Elimu staff responsibility" in str(exc)
    else:
        raise AssertionError("Unknown responsibility must be rejected.")


def test_invitation_supports_teaching_and_administrative_duty_on_one_membership():
    payload = invite_payload({
        "email": "teacher@example.org",
        "role": "teacher",
        "responsibilities": [RESPONSIBILITY_REGISTRAR],
        "is_teaching_staff": False,
        "teaching": {"subjects": ["Mathematics"]},
    })

    assert payload["role"] == "teacher"
    assert payload["responsibilities"] == [RESPONSIBILITY_REGISTRAR]
    assert payload["is_teaching_staff"] is True


def test_membership_document_persists_independent_responsibilities_and_teaching_status():
    member = membership_doc(
        school_id="school-1",
        user_id="staff-1",
        role="registrar",
        responsibilities=[RESPONSIBILITY_DIRECTOR_OF_STUDIES],
        is_teaching_staff=True,
        identity={"display_name": "Teacher Registrar"},
        teaching={"subjects": ["English"]},
    )

    assert member["role"] == "registrar"
    assert member["responsibilities"] == [RESPONSIBILITY_DIRECTOR_OF_STUDIES]
    assert member["is_teaching_staff"] is True
    assert member["teacher_name"]


def test_institutional_billing_is_reserved_for_owner_principal_and_director_of_studies():
    for role in (ROLE_OWNER, ROLE_PRINCIPAL):
        member = {"role": role, "status": "active", "permissions": []}
        assert can_manage_institutional_billing(member)
        assert has_permission(member, "subscription.manage")

    dos = {
        "role": "teacher",
        "status": "active",
        "responsibilities": [RESPONSIBILITY_DIRECTOR_OF_STUDIES],
        "permissions": [],
    }
    assert can_manage_institutional_billing(dos)
    assert has_permission(dos, "subscription.manage")


def test_institutional_billing_does_not_extend_to_bursar_registrar_or_deputy_principal():
    members = [
        {"role": "bursar", "status": "active"},
        {"role": "registrar", "status": "active"},
        {
            "role": "teacher",
            "status": "active",
            "responsibilities": [RESPONSIBILITY_DEPUTY_PRINCIPAL],
        },
        {
            "role": "teacher",
            "status": "active",
            "responsibilities": [RESPONSIBILITY_REGISTRAR],
        },
    ]
    for member in members:
        assert not can_manage_institutional_billing(member)
        assert not has_permission(member, "subscription.manage")


def test_institutional_billing_requires_active_membership_and_valid_dos_duty():
    assert not can_manage_institutional_billing({
        "role": ROLE_PRINCIPAL,
        "status": "revoked",
    })
    assert not can_manage_institutional_billing({
        "role": "teacher",
        "status": "active",
        "responsibilities": ["unknown_duty"],
    })


def test_institutional_billing_authority_survives_legacy_custom_permission_lists():
    principal = {
        "role": ROLE_PRINCIPAL,
        "status": "active",
        "permissions": ["school.view"],
    }
    dos = {
        "role": "teacher",
        "status": "active",
        "responsibilities": [RESPONSIBILITY_DIRECTOR_OF_STUDIES],
        "permissions": ["school.view"],
    }
    assert has_permission(principal, "subscription.manage")
    assert has_permission(dos, "subscription.manage")
