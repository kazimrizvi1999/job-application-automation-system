"""
Load per-user API credentials from UserSettings, decrypting as needed.
Falls back to global .env values when the user hasn't set their own.

Usage:
    keys = get_user_keys(user_id)
    groq_key = keys["groq_api_key"]   # may be "" if neither user nor env has one
"""

import config
from auth.encryption import decrypt
from database.db import get_session
from database.models import UserSettings


def get_user_keys(user_id: str) -> dict:
    """
    Return a dict of API credentials for the given user.
    User-supplied keys take priority; env values are the fallback.
    """
    session = get_session()
    row = session.get(UserSettings, user_id)
    session.close()

    def _d(val):
        """Decrypt if set, else return empty string."""
        return decrypt(val) if val else ""

    if row is None:
        return _env_defaults()

    return {
        # AI
        "groq_api_key":   _d(row.groq_api_key)   or config.GROQ_API_KEY,
        "gemini_api_key": _d(row.gemini_api_key)  or config.GEMINI_API_KEY,
        "ai_provider":    row.ai_provider          or config.AI_PROVIDER,

        # Email
        "email_sender":   row.email_sender         or config.EMAIL_SENDER,
        "email_password": _d(row.email_password)   or config.EMAIL_PASSWORD,
        "smtp_host":      row.smtp_host            or config.SMTP_HOST,
        "smtp_port":      row.smtp_port            or config.SMTP_PORT,

        # Third-party
        "hunter_api_key": _d(row.hunter_api_key)  or config.HUNTER_API_KEY,
        "rapidapi_key":   _d(row.rapidapi_key)     or config.RAPIDAPI_KEY,
    }


def _env_defaults() -> dict:
    return {
        "groq_api_key":   config.GROQ_API_KEY,
        "gemini_api_key": config.GEMINI_API_KEY,
        "ai_provider":    config.AI_PROVIDER,
        "email_sender":   config.EMAIL_SENDER,
        "email_password": config.EMAIL_PASSWORD,
        "smtp_host":      config.SMTP_HOST,
        "smtp_port":      config.SMTP_PORT,
        "hunter_api_key": config.HUNTER_API_KEY,
        "rapidapi_key":   config.RAPIDAPI_KEY,
    }
