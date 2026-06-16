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

# Only this user gets the global fallback API keys.
# Everyone else must supply their own in Settings.
ADMIN_USER_ID = "e0d6e20d-61dd-4f00-b628-8edbe31b8003"


def get_user_keys(user_id: str) -> dict:
    """
    Return a dict of API credentials for the given user.
    User-supplied keys always take priority.
    Global env fallback only applies to the admin user.
    """
    is_admin = user_id == ADMIN_USER_ID
    session = get_session()
    row = session.get(UserSettings, user_id)
    session.close()

    def _d(val):
        return decrypt(val) if val else ""

    def _fallback(val):
        return val if is_admin else ""

    if row is None:
        return _env_defaults() if is_admin else _empty_keys()

    return {
        # AI
        "groq_api_key":       _d(row.groq_api_key)       or _fallback(config.GROQ_API_KEY),
        "gemini_api_key":     _d(row.gemini_api_key)      or _fallback(config.GEMINI_API_KEY),
        "openrouter_api_key": _d(row.openrouter_api_key)  if hasattr(row, "openrouter_api_key") else _fallback(config.OPENROUTER_API_KEY),
        "ai_provider":        row.ai_provider              or config.AI_PROVIDER,

        # Email
        "email_sender":   row.email_sender         or _fallback(config.EMAIL_SENDER),
        "email_password": _d(row.email_password)   or _fallback(config.EMAIL_PASSWORD),
        "smtp_host":      row.smtp_host            or config.SMTP_HOST,
        "smtp_port":      row.smtp_port            or config.SMTP_PORT,

        # Third-party
        "hunter_api_key": _d(row.hunter_api_key)  or _fallback(config.HUNTER_API_KEY),
        "rapidapi_key":   _d(row.rapidapi_key)     or _fallback(config.RAPIDAPI_KEY),
    }


def _env_defaults() -> dict:
    return {
        "groq_api_key":       config.GROQ_API_KEY,
        "gemini_api_key":     config.GEMINI_API_KEY,
        "openrouter_api_key": config.OPENROUTER_API_KEY,
        "ai_provider":        config.AI_PROVIDER,
        "email_sender":   config.EMAIL_SENDER,
        "email_password": config.EMAIL_PASSWORD,
        "smtp_host":      config.SMTP_HOST,
        "smtp_port":      config.SMTP_PORT,
        "hunter_api_key": config.HUNTER_API_KEY,
        "rapidapi_key":   config.RAPIDAPI_KEY,
    }


def _empty_keys() -> dict:
    return {
        "groq_api_key":       "",
        "gemini_api_key":     "",
        "openrouter_api_key": "",
        "ai_provider":        config.AI_PROVIDER,
        "email_sender":   "",
        "email_password": "",
        "smtp_host":      config.SMTP_HOST,
        "smtp_port":      config.SMTP_PORT,
        "hunter_api_key": "",
        "rapidapi_key":   "",
    }
