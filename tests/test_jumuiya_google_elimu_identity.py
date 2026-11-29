from backend.jumuiya.core.identity import normalize_user
from backend.jumuiya.elimu.permissions import effective_permissions


def test_google_account_uses_canonical_database_id_for_elimu():
    identity = normalize_user({
        "_id": "revelacode-user-id",
        "id": "google-provider-subject",
        "user_id": "legacy-user-id",
        "email": "principal@example.test",
        "oauth_providers": {
            "google": {"sub": "google-provider-subject"},
        },
        "role": "user",
        "roles": ["user"],
        "verified": True,
    })

    # The platform JWT subject is the MongoDB user ID. Elimu membership
    # records use that same ID, never the Google provider subject or a stale alias.
    assert identity["id"] == "revelacode-user-id"
    assert identity["email"] == "principal@example.test"


def test_principal_default_permissions_include_staff_invitation():
    assert "staff.invite" in effective_permissions("principal")
