"""Content-signature validation for Shamba farm media uploads.

This module intentionally uses only the Python standard library so the
validation contract can be tested independently of Flask and Cloudinary.
"""
from pathlib import Path


VIDEO_SIGNATURES = {
    ".mp4": lambda header: len(header) >= 12 and header[4:8] == b"ftyp",
    ".m4v": lambda header: len(header) >= 12 and header[4:8] == b"ftyp",
    ".mov": lambda header: len(header) >= 12 and header[4:8] == b"ftyp",
    ".webm": lambda header: header.startswith(b"\\x1a\\x45\\xdf\\xa3"),
}


def validate_shamba_media_signature(file_path: str, extension: str, kind: str) -> bool:
    """Validate a video container or PDF signature against its filename extension."""
    suffix = str(extension or "").lower()
    media_kind = str(kind or "").lower()
    with Path(file_path).open("rb") as source:
        header = source.read(16)

    if media_kind == "video":
        validator = VIDEO_SIGNATURES.get(suffix)
        return bool(validator and validator(header))

    if media_kind == "document" and suffix == ".pdf":
        return header.startswith(b"%PDF-")

    return False
