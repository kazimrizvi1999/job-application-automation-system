"""
JWT authentication middleware for Flask.

Every protected route uses @require_auth.
Supabase now signs JWTs with ES256 (asymmetric). We fetch the public keys
from Supabase's JWKS endpoint and cache them in memory.
"""

from functools import wraps
from flask import g, jsonify, request
from jose import JWTError, jwt
from jose.backends import ECKey
import requests as http_requests
import config

_jwks_cache: dict = {}


def _get_jwks() -> dict:
    global _jwks_cache
    if _jwks_cache:
        return _jwks_cache
    url = f"{config.SUPABASE_URL}/auth/v1/.well-known/jwks.json"
    resp = http_requests.get(url, timeout=5)
    resp.raise_for_status()
    _jwks_cache = resp.json()
    return _jwks_cache


def _extract_bearer_token() -> str | None:
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[7:]
    return request.args.get("token") or None


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = _extract_bearer_token()
        if not token:
            return jsonify({"error": "Authentication required"}), 401

        try:
            # Try ES256 with JWKS first (new Supabase format)
            jwks = _get_jwks()
            payload = jwt.decode(
                token,
                jwks,
                algorithms=["ES256", "HS256"],
                audience="authenticated",
            )
            g.user_id = payload["sub"]
        except Exception:
            try:
                # Fall back to HS256 with shared secret (old format)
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
    return g.user_id
