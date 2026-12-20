from backend.jumuiya.elimu.permissions import (
    ROLE_EXAM_COORDINATOR,
    ROLE_LABELS,
    ROLE_PERMISSIONS,
    role_permissions,
)
from backend.jumuiya.elimu.staff.schemas import ALL_ROLES, ROLES


def test_exam_coordinator_is_an_assignable_staff_role():
    assert ROLE_EXAM_COORDINATOR in ROLES
    assert ROLE_EXAM_COORDINATOR in ALL_ROLES
    assert ROLE_LABELS[ROLE_EXAM_COORDINATOR] == "Examination Coordinator"


def test_exam_coordinator_can_coordinate_but_not_authorize_printing():
    permissions = role_permissions(ROLE_EXAM_COORDINATOR)

    assert {
        "examinations.view",
        "examinations.schedule",
        "examinations.notify",
        "examinations.coordinate",
        "examinations.moderate",
    }.issubset(permissions)

    # Printing/final authorization is deliberately not part of this role.
    assert "reports.print" not in permissions
    assert "school.settings" not in permissions
    assert "fees.view" not in permissions


def test_exam_coordinator_role_has_a_bounded_permission_ceiling():
    assert ROLE_PERMISSIONS[ROLE_EXAM_COORDINATOR] == role_permissions(
        ROLE_EXAM_COORDINATOR
    )
