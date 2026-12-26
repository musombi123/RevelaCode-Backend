from backend.jumuiya.shamba.media_validation import validate_shamba_media_signature


def test_mp4_m4v_and_mov_require_iso_base_media_file_signature(tmp_path):
    for extension in (".mp4", ".m4v", ".mov"):
        valid = tmp_path / f"valid{extension}"
        valid.write_bytes(b"\\x00\\x00\\x00\\x18ftypisom\\x00\\x00\\x02\\x00")
        assert validate_shamba_media_signature(str(valid), extension, "video")

        invalid = tmp_path / f"invalid{extension}"
        invalid.write_bytes(b"not a real video file")
        assert not validate_shamba_media_signature(str(invalid), extension, "video")


def test_webm_requires_ebml_signature(tmp_path):
    valid = tmp_path / "valid.webm"
    valid.write_bytes(b"\\x1a\\x45\\xdf\\xa3" + b"\\x00" * 12)
    assert validate_shamba_media_signature(str(valid), ".webm", "video")

    invalid = tmp_path / "invalid.webm"
    invalid.write_bytes(b"RIFFxxxxWEBP")
    assert not validate_shamba_media_signature(str(invalid), ".webm", "video")


def test_pdf_validation_is_limited_to_pdf_documents(tmp_path):
    valid = tmp_path / "evidence.pdf"
    valid.write_bytes(b"%PDF-1.7\\n")
    assert validate_shamba_media_signature(str(valid), ".pdf", "document")
    assert not validate_shamba_media_signature(str(valid), ".pdf", "video")
    assert not validate_shamba_media_signature(str(valid), ".jpg", "document")
