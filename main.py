"""
Main orchestrator — runs the full job application pipeline.
Can be invoked directly (python main.py) or by the scheduler.
"""

import logging
import sys
import time
from pathlib import Path

from database.db import init_db, get_session
from database.models import Job
from modules.job_discovery import discover_jobs
from modules.eligibility_checker import check_eligibility
from modules.resume_tailor import tailor_resume
from modules.cover_letter import generate_cover_letter
from modules.application_automation import apply_to_all
from modules.daily_report import generate_report, send_email_summary
import config

# ── Logging setup ─────────────────────────────────────────────────────────────

def setup_logging():
    log_file = config.LOGS_DIR / f"run_{__import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_file, encoding="utf-8"),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )
    return logging.getLogger("main")


def run_pipeline(auto_apply: bool = False, user_id: str = ""):
    logger = setup_logging()
    logger.info("=" * 60)
    logger.info("JOB APPLICATION PIPELINE STARTING")
    logger.info("=" * 60)

    # 1. Initialize DB
    init_db()
    logger.info("Database initialized.")

    # Load user-specific API keys (falls back to env for admin)
    from auth.user_keys import get_user_keys
    user_keys = get_user_keys(user_id) if user_id else None
    logger.info("User keys loaded for user: %s", user_id or "anonymous")

    # Load user-specific search keywords and visa status from DB
    user_keywords = None
    visa_status   = "f1"
    if user_id:
        import json as _json
        from database.models import UserSettings as _US
        _s = get_session()
        _row = _s.get(_US, user_id)
        _s.close()
        if _row:
            if _row.search_keywords:
                try:
                    user_keywords = _json.loads(_row.search_keywords)
                except Exception:
                    pass
            if _row.visa_status:
                visa_status = _row.visa_status
    # Resolve report recipient: user's email from Supabase Auth, else env fallback
    _user_email = ""
    if user_id:
        try:
            import requests as _req
            _r = _req.get(
                f"{config.SUPABASE_URL}/auth/v1/admin/users/{user_id}",
                headers={"apikey": config.SUPABASE_SERVICE_KEY,
                         "Authorization": f"Bearer {config.SUPABASE_SERVICE_KEY}"},
                timeout=5,
            )
            if _r.ok:
                _user_email = _r.json().get("email", "")
        except Exception:
            pass
    logger.info("Search keywords: %s", user_keywords or "(none set)")
    logger.info("Visa status: %s", visa_status)

    # 2. Discover jobs
    logger.info("\n[STEP 1] Discovering jobs...")
    new_job_ids = discover_jobs(user_id=user_id, user_keys=user_keys, keywords=user_keywords, visa_status=visa_status)
    logger.info("New jobs found: %d", len(new_job_ids))

    if not new_job_ids:
        logger.info("No new jobs. Generating report anyway.")
        report = generate_report(user_id=user_id)
        send_email_summary(report, recipient=_user_email)
        return

    # 3. Score and filter
    logger.info("\n[STEP 2] Scoring and filtering jobs...")
    qualified_ids, skipped_ids = check_eligibility(new_job_ids, user_id=user_id, visa_status=visa_status)
    logger.info("Qualified: %d | Skipped: %d", len(qualified_ids), len(skipped_ids))

    if not qualified_ids:
        logger.info("No qualifying jobs today. Generating report.")
        report = generate_report(user_id=user_id)
        send_email_summary(report, recipient=_user_email)
        return

    # Re-fetch qualified Job objects in a fresh session for tailoring
    session = get_session()
    qualified_jobs = session.query(Job).filter(Job.job_id.in_(qualified_ids)).all()
    session.close()

    # 4. Tailor resumes and cover letters
    logger.info("\n[STEP 3] Tailoring resumes and cover letters...")
    failed_ids = []
    for job in qualified_jobs:
        try:
            tailor_resume(job, user_keys=user_keys, user_id=user_id)
            generate_cover_letter(job, user_keys=user_keys)
            logger.info("  Done: %s @ %s", job.title, job.company)
            time.sleep(1)  # avoid API rate limits
        except Exception as e:
            logger.error("  FAILED tailoring for %s: %s", job.job_id, e)
            failed_ids.append(job.job_id)

    ready_ids = [j.job_id for j in qualified_jobs if j.job_id not in failed_ids]

    # Re-fetch for apply step
    session = get_session()
    ready_to_apply = session.query(Job).filter(Job.job_id.in_(ready_ids)).all()
    session.close()

    # 5. Apply
    if auto_apply and ready_to_apply:
        logger.info("\n[STEP 4] Applying to %d jobs...", len(ready_to_apply))
        results = apply_to_all(ready_to_apply)
        logger.info(
            "Applied: %d | Manual: %d | Errors: %d",
            len(results["applied"]),
            len(results["manual_required"]),
            len(results["error"]),
        )
    else:
        logger.info("\n[STEP 4] Auto-apply disabled. Skipping application step.")

    # 6. Report
    logger.info("\n[STEP 5] Generating daily report...")
    report = generate_report(user_id=user_id)
    logger.info("Report: %s", report)
    send_email_summary(report, recipient=_user_email)

    logger.info("\nPIPELINE COMPLETE.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Job Application Pipeline")
    parser.add_argument("--no-apply",      action="store_true", help="Skip auto-apply (tailor only)")
    parser.add_argument("--discover-only", action="store_true", help="Only discover and score jobs")
    parser.add_argument("--report-only",   action="store_true", help="Only generate today's report")
    parser.add_argument("--user-id",       default="",          help="Supabase user UUID (required for multi-user)")
    args = parser.parse_args()

    user_id = args.user_id

    if args.report_only:
        setup_logging()
        init_db()
        report = generate_report()
        send_email_summary(report)
    elif args.discover_only:
        setup_logging()
        init_db()
        import json as _json
        from database.models import UserSettings as _US
        _s = get_session()
        _row = _s.get(_US, user_id)
        _s.close()
        _user_keywords = None
        _visa_status   = "f1"
        if _row:
            if _row.search_keywords:
                try:
                    _user_keywords = _json.loads(_row.search_keywords)
                except Exception:
                    pass
            if _row.visa_status:
                _visa_status = _row.visa_status
        jobs = discover_jobs(user_id=user_id, keywords=_user_keywords, visa_status=_visa_status)
        if jobs:
            check_eligibility(jobs, user_id=user_id, visa_status=_visa_status)
    else:
        run_pipeline(auto_apply=not args.no_apply, user_id=user_id)
