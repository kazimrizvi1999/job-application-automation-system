"""
Supabase Storage helpers — upload, delete, and generate signed download URLs.

Bucket layout:
  resumes/        {user_id}/{filename}
  cover-letters/  {user_id}/{filename}

Requires SUPABASE_SERVICE_KEY in .env (service role key, not anon key).
"""

import logging
from pathlib import Path

import config

logger = logging.getLogger(__name__)

BUCKET_RESUMES       = "resumes"
BUCKET_COVER_LETTERS = "cover-letters"

_client = None


def _get_client():
    global _client
    if _client is None:
        if not config.SUPABASE_URL or not config.SUPABASE_SERVICE_KEY:
            raise RuntimeError(
                "SUPABASE_URL and SUPABASE_SERVICE_KEY must be set for file storage."
            )
        from supabase import create_client
        _client = create_client(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)
    return _client


def upload_file(local_path: str | Path, bucket: str, storage_path: str) -> str:
    """
    Upload a local file to Supabase Storage.
    Returns the storage_path (used as a stable DB reference).
    Overwrites if the file already exists.
    """
    local_path = Path(local_path)
    if not local_path.exists():
        raise FileNotFoundError(f"File not found: {local_path}")

    client = _get_client()
    with open(local_path, "rb") as f:
        data = f.read()

    content_type = _content_type(local_path.suffix)
    try:
        client.storage.from_(bucket).upload(
            path=storage_path,
            file=data,
            file_options={"content-type": content_type, "upsert": "true"},
        )
    except Exception as exc:
        # Try creating the bucket if it doesn't exist, then retry once
        if "not found" in str(exc).lower() or "does not exist" in str(exc).lower() or "404" in str(exc):
            try:
                client.storage.create_bucket(bucket, options={"public": False})
                logger.info("Created missing bucket: %s", bucket)
                client.storage.from_(bucket).upload(
                    path=storage_path,
                    file=data,
                    file_options={"content-type": content_type, "upsert": "true"},
                )
            except Exception as exc2:
                logger.error("Storage upload failed after bucket create: %s", exc2)
                raise exc2
        else:
            logger.error("Storage upload failed for %s: %s", storage_path, exc)
            raise

    logger.info("Uploaded %s → %s/%s", local_path.name, bucket, storage_path)
    return storage_path


def get_signed_url(bucket: str, storage_path: str, expires_in: int = 3600) -> str:
    """Return a signed URL valid for `expires_in` seconds."""
    client = _get_client()
    result = client.storage.from_(bucket).create_signed_url(storage_path, expires_in)
    return result["signedURL"]


def delete_file(bucket: str, storage_path: str) -> None:
    client = _get_client()
    client.storage.from_(bucket).remove([storage_path])


def upload_resume(user_id: str, local_path: str | Path) -> str:
    """Upload a resume file; returns the storage path."""
    p = Path(local_path)
    storage_path = f"{user_id}/{p.name}"
    return upload_file(p, BUCKET_RESUMES, storage_path)


def upload_cover_letter(user_id: str, local_path: str | Path) -> str:
    """Upload a cover letter file; returns the storage path."""
    p = Path(local_path)
    storage_path = f"{user_id}/{p.name}"
    return upload_file(p, BUCKET_COVER_LETTERS, storage_path)


def upload_apply_screenshot(user_id: str, job_id: str, png: bytes) -> str:
    """Store the filled-form screenshot of an apply attempt (private bucket)."""
    import time
    path = f"{user_id}/apply-screenshots/{job_id}-{int(time.time())}.png"
    client = _get_client()
    client.storage.from_(BUCKET_RESUMES).upload(
        path=path, file=png, file_options={"content-type": "image/png", "upsert": "true"})
    return path


def resume_signed_url(storage_path: str, expires_in: int = 3600) -> str:
    return get_signed_url(BUCKET_RESUMES, storage_path, expires_in)


def cover_letter_signed_url(storage_path: str, expires_in: int = 3600) -> str:
    return get_signed_url(BUCKET_COVER_LETTERS, storage_path, expires_in)


def _content_type(suffix: str) -> str:
    return {
        ".pdf":  "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".tex":  "text/plain",
    }.get(suffix.lower(), "application/octet-stream")
