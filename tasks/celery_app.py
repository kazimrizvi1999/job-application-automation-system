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

celery_app = Celery(
    "ezapply",
    broker=config.REDIS_URL,
    backend=config.REDIS_URL,
    include=["tasks.pipeline_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # Prevent tasks from staying in memory after completion
    task_acks_late=True,
    worker_prefetch_multiplier=1,
)
