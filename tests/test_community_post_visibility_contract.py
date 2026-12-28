from backend.jumuiya.community import schemas


def test_create_post_accepts_public_audience_and_media_attachments():
    payload = schemas.create_post_payload({
        "title": "Community update",
        "body": "A useful update for Jumuiya members.",
        "visibility": "public",
        "attachments": [{"media_id": "media-public-1"}],
    })

    assert payload["visibility"] == "public"
    assert payload["attachments"] == [{"media_id": "media-public-1"}]


def test_create_post_accepts_community_only_audience():
    payload = schemas.create_post_payload({
        "title": "Members update",
        "body": "An update intended for the community.",
        "visibility": "community",
    })

    assert payload["visibility"] == "community"


def test_update_post_preserves_explicit_audience_choice():
    payload = schemas.update_post_payload({
        "visibility": "community",
    })

    assert payload == {"visibility": "community"}


def test_create_post_rejects_unsupported_audience():
    try:
        schemas.create_post_payload({
            "title": "Invalid audience",
            "body": "This must not be accepted.",
            "visibility": "followers",
        })
    except ValueError as error:
        assert "visibility is invalid" in str(error).lower()
    else:
        raise AssertionError("Unsupported audience should be rejected.")
