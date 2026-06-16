"""
Celery tasks for background pipeline operations.

All tasks publish progress to Redis pub/sub on channel "logs:{user_id}".
The Flask SSE endpoint (/api/pipeline/logs) subscribes to this channel.

Task list:
  run_pipeline_task   — run main.py as subprocess (discover / tailor / full / report)
  tailor_job_task     — tailor resume + cover letter for a single job
  send_email_task     — send cold outreach email for a single job
"""

import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tasks.celery_app import celery_app
import config

logger = logging.getLogger(__name__)

# ── Redis log publisher ────────────────────────────────────────────────────────

def _get_redis():
    import redis, ssl as _ssl
    kwargs = {"ssl_cert_reqs": _ssl.CERT_NONE} if config.REDIS_URL.startswith("rediss://") else {}
    return redis.from_url(config.REDIS_URL, **kwargs)


def _publish(user_id: str, msg_type: str, msg: str) -> None:
    """Push a log message to the Redis pub/sub channel for this user."""
    r = _get_redis()
    r.publish(f"logs:{user_id}", json.dumps({"type": msg_type, "msg": msg}))


# ── Pipeline task ──────────────────────────────────────────────────────────────

_NOISE_PATTERNS = (
    "UnicodeEncodeError", "charmap codec", "Call stack:",
    "Traceback (most recent", "stream.write", "logging/__init__",
)

@celery_app.task(name="tasks.run_pipeline", bind=True)
def run_pipeline_task(self, mode: str, user_id: str) -> None:
    """Run main.py as a subprocess and stream stdout to Redis pub/sub."""
    import subprocess

    _publish(user_id, "start", f"Starting pipeline: {mode}")

    base_dir = Path(__file__).parent.parent
    script   = str(base_dir / "main.py")
    args     = [sys.executable, script, "--user-id", user_id]

    if mode == "discover":
        args.append("--discover-only")
    elif mode == "tailor":
        args.append("--no-apply")
    elif mode == "report":
        args.append("--report-only")

    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.Popen(
            args,
            cwd=str(base_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        for line in proc.stdout:
            line = line.rstrip()
            if line and not any(p in line for p in _NOISE_PATTERNS):
                _publish(user_id, "log", line)
        proc.wait()
        rc = proc.returncode
        if rc == 0:
            _publish(user_id, "done", f"Pipeline finished (exit {rc})")
        else:
            _publish(user_id, "error", f"Pipeline exited with code {rc}")
    except Exception as exc:
        _publish(user_id, "error", str(exc))
        raise
    finally:
        # Always clear the lock so the user can re-run immediately
        _get_redis().delete(f"pipeline_running:{user_id}")


# ── Tailor job task ────────────────────────────────────────────────────────────

@celery_app.task(name="tasks.tailor_job", bind=True)
def tailor_job_task(self, job_id: str, user_id: str) -> None:
    """Tailor resume + cover letter for a job and upload to Supabase Storage."""
    from database.db import get_session
    from database.models import Job

    session = get_session()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=user_id).first()
    session.close()

    if not job:
        _publish(user_id, "error", f"Job {job_id} not found")
        return

    try:
        from modules.resume_tailor import tailor_resume
        from modules.cover_letter import generate_cover_letter
        from auth.user_keys import get_user_keys
        user_keys = get_user_keys(user_id)

        _publish(user_id, "log", f"Tailoring resume for {job.title} @ {job.company}…")
        tailor_resume(job, user_keys=user_keys, user_id=user_id)
        _publish(user_id, "log", "Resume tailored — generating cover letter…")
        generate_cover_letter(job, user_keys=user_keys)
        _publish(user_id, "done", "Tailoring complete!")
    except Exception as exc:
        _publish(user_id, "error", f"Tailoring failed: {exc}")
        raise


# ── Send email task ────────────────────────────────────────────────────────────

@celery_app.task(name="tasks.send_email", bind=True)
def send_email_task(
    self,
    job_id: str,
    user_id: str,
    to_email: str,
    subject: str,
    body: str,
) -> None:
    """Send a cold outreach email and log the result."""
    from database.db import get_session
    from database.models import Job, ApplicationLog
    from modules.email_outreach import _send_email
    from auth.user_keys import get_user_keys

    session = get_session()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=user_id).first()
    session.close()

    resume_path = job.tailored_resume_pdf if job else ""

    user_keys = get_user_keys(user_id)

    _publish(user_id, "log", f"Sending email to {to_email}…")
    try:
        sent = _send_email(to_email, subject, body, resume_path, user_keys=user_keys)
        if sent:
            s2 = get_session()
            s2.add(ApplicationLog(
                job_id=job_id, user_id=user_id,
                event="email_outreach",
                detail=f"Cold email sent to {to_email} | Subject: {subject}",
            ))
            s2.commit()
            s2.close()
            _publish(user_id, "done", f"Email sent to {to_email}!")
        else:
            _publish(user_id, "error", "Send failed — check email credentials in Settings")
    except Exception as exc:
        _publish(user_id, "error", f"Send failed: {exc}")
        raise
