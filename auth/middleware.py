"""
JWT authentication middleware for Flask.

Every protected route uses @require_auth.
The Supabase JWT is validated locally using the project's JWT secret —
no network round-trip required.
"""

from functools import wraps

from flask import g, jsonify, request
from jose import JWTError, jwt

import config


def _extract_bearer_token() -> str | None:
    """Pull the raw JWT from the Authorization header or ?token= query param (for SSE)."""
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:]
    # EventSource cannot send headers — fall back to ?token= query param
    return request.args.get("token") or None


def require_auth(f):
    """Decorator that validates the Supabase JWT and sets g.user_id."""
    @wraps(f)
    def decorated(*args, **kwargs):
        token = _extract_bearer_token()
        if not token:
            return jsonify({"error": "Authentication required"}), 401

        try:
            payload = jwt.decode(
                token,
                config.SUPABASE_JWT_SECRET,
                algorithms=["HS256"],
                audience="authenticated",
            )
            g.user_id = payload["sub"]
        except JWTError:
            return jsonify({"error": "Invalid or expired token"}), 401

        return f(*args, **kwargs)

    return decorated


def current_user_id() -> str:
    """Return the authenticated user's UUID (must be called inside a @require_auth route)."""
    return g.user_id
