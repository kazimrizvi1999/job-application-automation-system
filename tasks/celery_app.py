"""
Celery application instance.

Start workers with:
    celery -A tasks.celery_app worker --loglevel=info

Requires Redis: set REDIS_URL in .env (defaults to redis://localhost:6379/0).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from celery import Celery
import config

import ssl as _ssl

# For Upstash / managed TLS Redis: append ssl_cert_reqs=CERT_NONE to the URL
# so both kombu (broker) and redis-py (backend) accept TLS without cert verification.
def _tls_url(url: str) -> str:
    if url.startswith("rediss://") and "ssl_cert_reqs" not in url:
        sep = "&" if "?" in url else "?"
        return url + sep + "ssl_cert_reqs=CERT_NONE"
    return url

_broker_url  = _tls_url(config.REDIS_URL)
_backend_url = _tls_url(config.REDIS_URL)

celery_app = Celery(
    "ezapply",
    broker=_broker_url,
    backend=_backend_url,
    include=["tasks.pipeline_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={"tasks.apply_job": {"queue": "apply"}},
    # Managed Redis allows only a few dozen clients. Keep each process's pools small so
    # web + workers (and overlapping instances during a deploy) stay under the limit.
    broker_pool_limit=2,
    redis_max_connections=10,
    worker_enable_remote_control=False,
)
