"""
Symmetric encryption for sensitive values stored in the database (API keys, passwords).

Uses Fernet (AES-128-CBC + HMAC-SHA256) from the `cryptography` package.
If ENCRYPTION_KEY is not set, values are stored as plaintext with a warning —
acceptable for local dev, not for production.
"""

import base64
import logging

import config

logger = logging.getLogger(__name__)

_fernet = None


def _get_fernet():
    global _fernet
    if _fernet is not None:
        return _fernet

    key = config.ENCRYPTION_KEY
    if not key:
        return None  # plaintext mode

    from cryptography.fernet import Fernet
    _fernet = Fernet(key.encode() if isinstance(key, str) else key)
    return _fernet


def encrypt(value: str) -> str:
    """Encrypt a string. Returns the encrypted value (base64 string)."""
    if not value:
        return value
    f = _get_fernet()
    if f is None:
        logger.warning("ENCRYPTION_KEY not set — storing API key in plaintext")
        return value
    return f.encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    """Decrypt a previously encrypted string. Returns plaintext."""
    if not value:
        return value
    f = _get_fernet()
    if f is None:
        return value  # plaintext mode — return as-is
    try:
        return f.decrypt(value.encode()).decode()
    except Exception:
        # Value may have been stored before encryption was enabled
        return value
