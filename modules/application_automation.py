"""
Application Automation Module
Auto-applies via Playwright on Indeed Easy Apply and LinkedIn Easy Apply.
Falls back to opening browser for manual input on complex portals.
"""

import logging
import time
from datetime import datetime, timezone

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    sync_playwright = None
    PWTimeout = Exception

import config
from database.db import get_session
from database.models import Job, ApplicationLog

_contact_cache: dict | None = None


def _get_contact() -> dict:
    global _contact_cache
    if _contact_cache is None:
        _contact_cache = config.get_contact()
    return _contact_cache

logger = logging.getLogger(__name__)

INDEED_DOMAIN = "indeed.com"
LINKEDIN_DOMAIN = "linkedin.com"


class ApplicationError(Exception):
    pass


def _is_indeed(url: str) -> bool:
    return INDEED_DOMAIN in url


def _is_linkedin(url: str) -> bool:
    return LINKEDIN_DOMAIN in url


def _mark_status(session, job: Job, status: str, notes: str = ""):
    db_job = session.get(Job, job.job_id)
    db_job.status = status
    if status == "applied":
        db_job.applied_at = datetime.now(timezone.utc)
    db_job.application_notes = notes
    session.add(ApplicationLog(
        job_id=job.job_id,
        event=status,
        detail=notes
    ))
    session.commit()
    logger.info("[%s] %s @ %s — %s", status.upper(), job.title, job.company, notes)


def _apply_indeed_easy(page, job: Job):
    """Attempt Indeed Easy Apply flow."""
    page.goto(job.url, timeout=30000)
    page.wait_for_load_state("networkidle", timeout=15000)

    # Look for Easy Apply button
    easy_apply = page.query_selector("button[id*='indeedApplyButton'], button:has-text('Apply now'), button:has-text('Easy Apply')")
    if not easy_apply:
        raise ApplicationError("No Easy Apply button found on Indeed")

    easy_apply.click()
    page.wait_for_timeout(2000)

    # Handle multi-step form
    steps = 0
    while steps < 10:
        steps += 1
        # Fill contact info if prompted
        _c = _get_contact()
        name_field = page.query_selector("input[name='name'], input[id*='applicant.name']")
        if name_field and not name_field.input_value():
            name_field.fill(_c.get("name", ""))

        email_field = page.query_selector("input[type='email']")
        if email_field and not email_field.input_value():
            email_field.fill(_c.get("email", "") or config.EMAIL_SENDER)

        phone_field = page.query_selector("input[type='tel']")
        if phone_field and not phone_field.input_value():
            phone_field.fill(_c.get("phone", "").replace("-", "").replace(" ", ""))

        # Upload resume if prompted
        resume_upload = page.query_selector("input[type='file']")
        if resume_upload and job.tailored_resume_pdf:
            resume_upload.set_input_files(job.tailored_resume_pdf)
            page.wait_for_timeout(1500)

        # Work authorization questions
        for selector_text in ["Yes", "I am authorized", "No sponsorship needed"]:
            btn = page.query_selector(f"label:has-text('{selector_text}'), input[value='{selector_text}']")
            if btn:
                btn.click()

        # Check for sponsorship question and answer appropriately
        sponsorship_q = page.query_selector("label:has-text('sponsorship'), p:has-text('sponsorship')")
        if sponsorship_q:
            # Select "No" for "Will you require sponsorship?" type questions
            no_btn = page.query_selector("label:has-text('No') + input, input[value='No']")
            if no_btn:
                no_btn.click()

        # Try to advance
        next_btn = page.query_selector("button:has-text('Continue'), button:has-text('Next'), button:has-text('Submit')")
        if not next_btn:
            break

        btn_text = next_btn.inner_text().strip().lower()
        next_btn.click()
        page.wait_for_timeout(2000)

        if "submit" in btn_text:
            # Successfully submitted
            return

    raise ApplicationError("Could not complete Indeed Easy Apply flow automatically")


def _apply_linkedin_easy(page, job: Job):
    """Attempt LinkedIn Easy Apply flow."""
    page.goto(job.url, timeout=30000)
    page.wait_for_load_state("networkidle", timeout=15000)

    easy_apply_btn = page.query_selector("button.jobs-apply-button, button:has-text('Easy Apply')")
    if not easy_apply_btn:
        raise ApplicationError("No LinkedIn Easy Apply button found")

    easy_apply_btn.click()
    page.wait_for_timeout(2000)

    steps = 0
    while steps < 15:
        steps += 1

        # Upload resume
        resume_upload = page.query_selector("input[type='file']")
        if resume_upload and job.tailored_resume_pdf:
            try:
                resume_upload.set_input_files(job.tailored_resume_pdf)
                page.wait_for_timeout(1500)
            except Exception:
                pass

        # Fill phone if empty
        phone_field = page.query_selector("input[id*='phoneNumber']")
        if phone_field and not phone_field.input_value():
            _c = _get_contact()
            phone_field.fill(_c.get("phone", "").replace("-", "").replace(" ", ""))

        # Handle work authorization radio buttons
        for text in ["Yes", "I do not require sponsorship", "No"]:
            radio = page.query_selector(f"label:has-text('{text}')")
            if radio:
                radio.click()
                break

        # Check for "Are you legally authorized to work?" — always Yes
        auth_label = page.query_selector("label:has-text('authorized to work')")
        if auth_label:
            yes_radio = page.query_selector("input[value='Yes'], label:has-text('Yes')")
            if yes_radio:
                yes_radio.click()

        # Advance or submit
        submit_btn = page.query_selector("button[aria-label='Submit application']")
        if submit_btn:
            submit_btn.click()
            page.wait_for_timeout(2000)
            return

        next_btn = page.query_selector("button[aria-label='Continue to next step'], button:has-text('Next'), button:has-text('Review')")
        if next_btn:
            next_btn.click()
            page.wait_for_timeout(2000)
        else:
            break

    raise ApplicationError("Could not complete LinkedIn Easy Apply flow")


def _open_for_manual(browser_context, job: Job):
    """Open job URL in browser and leave it for manual application."""
    page = browser_context.new_page()
    page.goto(job.url, timeout=30000)
    logger.info("Opened browser for manual application: %s @ %s", job.title, job.company)
    # Don't close — leave open for user
    return page


def apply_to_job(job: Job) -> str:
    """
    Attempt to auto-apply. Returns final status string:
    'applied' | 'manual_required' | 'error'
    """
    session = get_session()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=300)
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()

        try:
            if _is_indeed(job.url):
                _apply_indeed_easy(page, job)
                _mark_status(session, job, "applied", "Auto-applied via Indeed Easy Apply")
                result = "applied"

            elif _is_linkedin(job.url):
                _apply_linkedin_easy(page, job)
                _mark_status(session, job, "applied", "Auto-applied via LinkedIn Easy Apply")
                result = "applied"

            else:
                # Unknown portal — open for manual
                _open_for_manual(context, job)
                _mark_status(session, job, "manual_required", f"Non-standard portal: {job.url}")
                input(f"\n[MANUAL ACTION REQUIRED]\nPlease complete the application for:\n  {job.title} @ {job.company}\n  {job.url}\n\nPress ENTER when done...")
                _mark_status(session, job, "applied", "Manually applied by user")
                result = "applied"

        except ApplicationError as e:
            logger.warning("Easy Apply failed for %s: %s — opening for manual", job.job_id, e)
            _open_for_manual(context, job)
            _mark_status(session, job, "manual_required", str(e))
            input(f"\n[MANUAL ACTION REQUIRED]\n{job.title} @ {job.company}\n{job.url}\nPress ENTER when done...")
            result = "manual_required"

        except PWTimeout as e:
            logger.error("Playwright timeout for %s: %s", job.job_id, e)
            _mark_status(session, job, "error", f"Timeout: {e}")
            result = "error"

        except Exception as e:
            logger.error("Unexpected error applying to %s: %s", job.job_id, e)
            _mark_status(session, job, "error", str(e))
            result = "error"

        finally:
            time.sleep(2)
            try:
                browser.close()
            except Exception:
                pass
            session.close()

    return result


def apply_to_all(qualified_jobs: list[Job]) -> dict:
    """Apply to all qualified jobs. Returns summary dict."""
    results = {"applied": [], "manual_required": [], "error": []}
    for job in qualified_jobs:
        status = apply_to_job(job)
        results[status].append(job)
        time.sleep(3)   # polite delay between applications
    return results
