"""
Daily Report Module
Generates a Markdown report and sends a summary email.
"""

import logging
import smtplib
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from sqlalchemy import func

import config
from database.db import get_session
from database.models import Job

logger = logging.getLogger(__name__)


def _get_stats(session, since: datetime, user_id: str = "") -> dict:
    def _base(q):
        return q.filter(Job.user_id == user_id) if user_id else q

    def count(status):
        return _base(session.query(func.count(Job.job_id)).filter(Job.status == status)).scalar() or 0

    today_found = _base(session.query(func.count(Job.job_id)).filter(
        Job.date_found >= since
    )).scalar() or 0

    today_qualified = _base(session.query(func.count(Job.job_id)).filter(
        Job.date_found >= since,
        Job.status.in_(["qualified", "applied", "manual_required"])
    )).scalar() or 0

    today_applied = _base(session.query(func.count(Job.job_id)).filter(
        Job.date_found >= since,
        Job.status == "applied"
    )).scalar() or 0

    today_manual = _base(session.query(func.count(Job.job_id)).filter(
        Job.date_found >= since,
        Job.status == "manual_required"
    )).scalar() or 0

    today_jobs = _base(session.query(Job).filter(
        Job.date_found >= since
    )).order_by(Job.match_score.desc()).all()

    return {
        "today_found": today_found,
        "today_qualified": today_qualified,
        "today_applied": today_applied,
        "today_manual": today_manual,
        "total_applied": count("applied"),
        "total_manual": count("manual_required"),
        "total_pending": count("pending") + count("qualified"),
        "total_skipped": count("skipped"),
        "today_jobs": today_jobs,
    }


def generate_report(user_id: str = "") -> Path:
    session = get_session()
    since = datetime.now(timezone.utc) - timedelta(days=1)
    stats = _get_stats(session, since, user_id=user_id)
    session.close()

    date_str = datetime.now().strftime("%Y-%m-%d")
    report_path = config.REPORTS_DIR / f"report_{date_str}.md"

    lines = [
        f"# Job Application Report — {date_str}",
        "",
        "## Today's Summary",
        "",
        f"| Metric | Count |",
        f"|--------|-------|",
        f"| Jobs discovered today | {stats['today_found']} |",
        f"| Jobs qualified (score ≥{config.MIN_MATCH_SCORE}) | {stats['today_qualified']} |",
        f"| Applications submitted | {stats['today_applied']} |",
        f"| Needing manual action | {stats['today_manual']} |",
        "",
        "## All-Time Totals",
        "",
        f"| Metric | Count |",
        f"|--------|-------|",
        f"| Total applied | {stats['total_applied']} |",
        f"| Total manual required | {stats['total_manual']} |",
        f"| Total pending/qualified | {stats['total_pending']} |",
        f"| Total skipped (OPT/score) | {stats['total_skipped']} |",
        "",
        "## Jobs Found Today",
        "",
    ]

    if stats["today_jobs"]:
        lines.append("| # | Title | Company | Location | Score | Status | URL |")
        lines.append("|---|-------|---------|----------|-------|--------|-----|")
        for i, job in enumerate(stats["today_jobs"], 1):
            score = f"{job.match_score:.0f}" if job.match_score else "—"
            url_md = f"[Apply]({job.url})" if job.url else "—"
            lines.append(
                f"| {i} | {job.title} | {job.company} | {job.location or '—'} "
                f"| {score} | {job.status} | {url_md} |"
            )
    else:
        lines.append("_No new jobs found today._")

    lines += [
        "",
        "---",
        f"_Generated at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}_",
    ]

    report_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Report written: %s", report_path)
    return report_path


def send_email_summary(report_path: Path, recipient: str = ""):
    if not config.EMAIL_PASSWORD:
        logger.warning("Email password not configured — skipping email.")
        return

    to_addr  = recipient or config.EMAIL_RECIPIENT
    date_str = datetime.now().strftime("%Y-%m-%d")
    subject  = f"Job Application Summary — {date_str}"

    body_text = report_path.read_text(encoding="utf-8")

    # Convert basic MD to HTML for nicer email
    html_lines = []
    for line in body_text.splitlines():
        if line.startswith("# "):
            html_lines.append(f"<h1>{line[2:]}</h1>")
        elif line.startswith("## "):
            html_lines.append(f"<h2>{line[3:]}</h2>")
        elif line.startswith("| "):
            if "---" in line:
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(c.replace("-", "").replace(" ", "") == "" for c in cells):
                continue
            row = "".join(f"<td style='padding:4px 8px;border:1px solid #ddd'>{c}</td>" for c in cells)
            html_lines.append(f"<tr>{row}</tr>")
        elif line.startswith("_") and line.endswith("_"):
            html_lines.append(f"<p><em>{line.strip('_')}</em></p>")
        elif line.strip() == "---":
            html_lines.append("<hr>")
        elif line.strip():
            html_lines.append(f"<p>{line}</p>")

    html_body = f"""
    <html><body style='font-family:Arial,sans-serif;max-width:800px;margin:auto'>
    {''.join(html_lines)}
    </body></html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.EMAIL_SENDER
    msg["To"] = to_addr
    msg.attach(MIMEText(body_text, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.login(config.EMAIL_SENDER, config.EMAIL_PASSWORD)
            smtp.sendmail(config.EMAIL_SENDER, to_addr, msg.as_string())
        logger.info("Summary email sent to %s", to_addr)
    except Exception as e:
        logger.error("Failed to send email: %s", e)
