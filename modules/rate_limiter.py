"""
Daily tailoring quota check — stored in Redis alongside the pipeline_running lock.
Key: tailoring_count:{user_id}:{YYYY-MM-DD}  →  integer count, expires at midnight UTC.
"""

import logging
from datetime import datetime, timezone, timedelta

import config

logger = logging.getLogger(__name__)

DAILY_LIMIT = int(__import__('os').getenv("DAILY_TAILOR_LIMIT", "200"))


def _get_redis():
    import redis, ssl as _ssl
    kwargs = {"ssl_cert_reqs": _ssl.CERT_NONE} if config.REDIS_URL.startswith("rediss://") else {}
    return redis.from_url(config.REDIS_URL, **kwargs)


def _today_key(user_id: str) -> str:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"tailoring_count:{user_id}:{day}"


def check_and_increment(user_id: str) -> dict:
    """
    Returns {"allowed": True} and increments counter, or
    {"allowed": False, "reason": "...", "remaining": 0}.
    """
    try:
        r = _get_redis()
        key = _today_key(user_id)
        count = r.get(key)
        current = int(count) if count else 0

        if current >= DAILY_LIMIT:
            return {
                "allowed":   False,
                "reason":    f"Daily tailoring limit reached ({DAILY_LIMIT}/day). Resets at midnight UTC.",
                "used":      current,
                "remaining": 0,
            }

        pipe = r.pipeline()
        pipe.incr(key)
        # Expire at end of UTC day
        now = datetime.now(timezone.utc)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        pipe.expireat(key, int(midnight.timestamp()))
        pipe.execute()

        return {
            "allowed":   True,
            "used":      current + 1,
            "remaining": DAILY_LIMIT - current - 1,
        }
    except Exception as exc:
        logger.warning("Rate limiter Redis error (allowing request): %s", exc)
        return {"allowed": True, "used": 0, "remaining": DAILY_LIMIT}


def get_usage(user_id: str) -> dict:
    """Return current usage without incrementing."""
    try:
        r = _get_redis()
        count = r.get(_today_key(user_id))
        used = int(count) if count else 0
        return {"used": used, "remaining": max(0, DAILY_LIMIT - used), "limit": DAILY_LIMIT}
    except Exception:
        return {"used": 0, "remaining": DAILY_LIMIT, "limit": DAILY_LIMIT}
