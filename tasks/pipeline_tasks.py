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


# ── Apply task (swipe-approved jobs only) ──────────────────────────────────────

def _resume_file(job, display_name: str = "") -> str:
    """Return a local path to the job's tailored résumé PDF, downloading from Storage if needed.

    The employer sees this file's name, so use a clean one ("Resume_Ada_Lovelace.pdf")
    rather than a temp name or the internal storage name.
    """
    import re
    import tempfile
    import requests
    ref = job.tailored_resume_pdf
    if not ref:
        raise ValueError("No tailored résumé yet — tailor this job first.")
    base = re.sub(r"[^A-Za-z0-9]+", "_", display_name).strip("_")
    fname = f"Resume_{base}.pdf" if base else "Resume.pdf"
    if os.path.exists(ref):
        dest = os.path.join(tempfile.mkdtemp(prefix="apply_"), fname)
        import shutil
        shutil.copyfile(ref, dest)
        return dest
    from storage.supabase_storage import resume_signed_url
    resp = requests.get(resume_signed_url(ref), timeout=30)
    resp.raise_for_status()
    dest = os.path.join(tempfile.mkdtemp(prefix="apply_"), fname)
    with open(dest, "wb") as f:
        f.write(resp.content)
    return dest


@celery_app.task(name="tasks.apply_job", bind=True, max_retries=24)
def apply_job_task(self, job_id: str, user_id: str) -> None:
    """Fill and (unless dry-run) submit the application for a job the user swiped right on."""
    import time
    from datetime import datetime, timedelta, timezone
    from database.db import get_session
    from database.models import Job, ApplicationLog, UserSettings
    from modules.ats_apply import apply_to_job, build_profile

    session = get_session()
    try:
        # Recover jobs stranded in "applying" (worker killed mid-run, e.g. out of memory).
        stale = datetime.now(timezone.utc) - timedelta(minutes=15)
        for sj in session.query(Job).filter(Job.user_id == user_id, Job.status == "applying").all():
            last = session.query(ApplicationLog).filter_by(job_id=sj.job_id, user_id=user_id) \
                .order_by(ApplicationLog.id.desc()).first()
            ts = last.timestamp if last and last.timestamp else None
            if ts is not None and ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts is None or ts < stale:
                sj.status = "manual_required"
                sj.application_notes = ("The apply worker stopped before finishing this one (it ran out of "
                                        "memory). Nothing was submitted. Apply by hand or swipe again.")
                session.add(ApplicationLog(job_id=sj.job_id, user_id=user_id, event="apply_attempt",
                                           detail=sj.application_notes))
        session.commit()
        since = datetime.now(timezone.utc) - timedelta(days=1)
        done_today = session.query(ApplicationLog).filter(
            ApplicationLog.user_id == user_id,
            ApplicationLog.event == "apply_attempt",
            ApplicationLog.timestamp >= since,
        ).count()
        if done_today >= config.APPLY_DAILY_CAP:
            _publish(user_id, "log", f"Daily apply cap ({config.APPLY_DAILY_CAP}) reached — will retry in 1h")
            raise self.retry(countdown=3600)

        # Atomic claim: only a job still in "approved" may proceed.
        claimed = session.query(Job).filter(
            Job.job_id == job_id, Job.user_id == user_id, Job.status == "approved"
        ).update({"status": "applying"})
        session.commit()
        if not claimed:
            return

        job = session.query(Job).filter_by(job_id=job_id, user_id=user_id).first()
        settings = session.get(UserSettings, user_id)
        resume_master = json.loads(settings.resume_master) if settings and settings.resume_master else {}
        answers = json.loads(settings.profile_answers) if settings and settings.profile_answers else {}

        status, notes, shot_ref, resume_name = "manual_required", "", "", ""
        questions: list = []
        try:
            profile = build_profile(resume_master, answers)
            profile["_bank"] = answers.get("_bank") or {}   # answers the user typed per question
            from modules import mail_codes
            if mail_codes.configured():
                profile["email"] = mail_codes.application_address()   # codes arrive in the dedicated mailbox
            resume_path = _resume_file(job, profile.get("full_name", ""))
            resume_name = os.path.basename(resume_path)
            _publish(user_id, "log", f"Applying: {job.title} @ {job.company}")
            result = apply_to_job(job.url, profile, resume_path, dry_run=config.APPLY_DRY_RUN)
            notes = result.notes
            questions = list(getattr(result, "questions", None) or [])
            if result.screenshot:
                try:
                    from storage.supabase_storage import upload_apply_screenshot
                    shot_ref = upload_apply_screenshot(user_id, job_id, result.screenshot)
                except Exception as shot_err:
                    logger.warning("Could not store apply screenshot: %s", shot_err)
            if result.status == "applied":
                status = "applied"
                job.applied_at = datetime.now(timezone.utc)
            elif result.status == "dry_run":
                notes = "Dry run — form filled but NOT submitted. Apply manually."
        except Exception as exc:
            notes = f"Apply failed: {exc}"
            logger.exception("apply_job_task failed for %s", job_id)

        job.status = status
        job.application_notes = notes
        detail = notes + (f" | Résumé sent: {resume_name}" if resume_name else "")
        session.add(ApplicationLog(job_id=job_id, user_id=user_id, event="apply_attempt", detail=detail))
        if questions:
            session.add(ApplicationLog(job_id=job_id, user_id=user_id, event="apply_questions",
                                       detail=json.dumps(questions)[:30000]))
        if shot_ref:
            session.add(ApplicationLog(job_id=job_id, user_id=user_id,
                                       event="apply_screenshot", detail=shot_ref))
        session.commit()
        _publish(user_id, "done" if status == "applied" else "log", f"{job.company}: {status} — {notes}")

        if status == "applied":
            time.sleep(30)   # spacing between real submissions
    finally:
        session.close()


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
