"""
Flask web dashboard for the Job Application System.
Run with: python ui/app.py
Then open: http://localhost:5000
"""

import json
import os
import queue
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, send_file

# Add parent dir to path so we can import project modules
sys.path.insert(0, str(Path(__file__).parent.parent))

from database.db import get_session, init_db
from database.models import Job, ApplicationLog
from sqlalchemy import func

app = Flask(__name__)
BASE_DIR = Path(__file__).parent.parent

# Global log queue for SSE streaming
log_queue: queue.Queue = queue.Queue()
pipeline_running = False


# ── helpers ───────────────────────────────────────────────────────────────────

def job_to_dict(job: Job) -> dict:
    return {
        "job_id": job.job_id,
        "title": job.title,
        "company": job.company,
        "location": job.location or "",
        "url": job.url,
        "source": job.source or "",
        "match_score": round(job.match_score or 0),
        "status": job.status,
        "opt_compatible": job.opt_compatible,
        "date_posted": job.date_posted.strftime("%b %d") if job.date_posted else "",
        "date_found": job.date_found.strftime("%b %d %H:%M") if job.date_found else "",
        "applied_at": job.applied_at.strftime("%b %d %H:%M") if job.applied_at else "",
        "has_resume": bool(job.tailored_resume_pdf),
        "has_cover_letter": bool(job.cover_letter_pdf),
        "skip_reason": job.skip_reason or "",
        "score_breakdown": json.loads(job.score_breakdown) if job.score_breakdown else {},
    }


def get_stats(session) -> dict:
    def count(status):
        return session.query(func.count(Job.job_id)).filter(Job.status == status).scalar() or 0

    return {
        "total": session.query(func.count(Job.job_id)).scalar() or 0,
        "qualified": count("qualified"),
        "applied": count("applied"),
        "manual_required": count("manual_required"),
        "skipped": count("skipped"),
        "pending": count("pending"),
    }


# ── routes ────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    init_db()
    session = get_session()
    stats = get_stats(session)
    session.close()
    return render_template("index.html", stats=stats)


@app.route("/api/jobs")
def api_jobs():
    session = get_session()
    status_filter = request.args.get("status", "all")
    search = request.args.get("search", "").lower()

    q = session.query(Job)
    if status_filter != "all":
        q = q.filter(Job.status == status_filter)
    jobs = q.order_by(Job.date_found.desc()).all()

    if search:
        jobs = [j for j in jobs if search in j.title.lower()
                or search in (j.company or "").lower()
                or search in (j.location or "").lower()]

    result = [job_to_dict(j) for j in jobs]
    session.close()
    return jsonify(result)


@app.route("/api/stats")
def api_stats():
    session = get_session()
    stats = get_stats(session)
    session.close()
    return jsonify(stats)


@app.route("/api/job/<job_id>")
def api_job_detail(job_id):
    session = get_session()
    job = session.get(Job, job_id)
    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404
    logs = session.query(ApplicationLog).filter(
        ApplicationLog.job_id == job_id
    ).order_by(ApplicationLog.timestamp).all()
    data = job_to_dict(job)
    data["logs"] = [
        {"event": l.event, "detail": l.detail,
         "time": l.timestamp.strftime("%H:%M:%S") if l.timestamp else ""}
        for l in logs
    ]
    session.close()
    return jsonify(data)


@app.route("/api/job/<job_id>/status", methods=["POST"])
def api_update_status(job_id):
    session = get_session()
    job = session.get(Job, job_id)
    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404
    new_status = request.json.get("status")
    allowed = ["pending", "qualified", "applied", "manual_required", "skipped", "rejected"]
    if new_status not in allowed:
        session.close()
        return jsonify({"error": "Invalid status"}), 400
    job.status = new_status
    if new_status == "applied":
        job.applied_at = datetime.now(timezone.utc)
    session.add(ApplicationLog(job_id=job_id, event=new_status, detail="Manually updated via UI"))
    session.commit()
    session.close()
    return jsonify({"ok": True})


@app.route("/api/reports")
def api_reports():
    reports_dir = BASE_DIR / "reports"
    files = sorted(reports_dir.glob("report_*.md"), reverse=True)
    return jsonify([f.name for f in files[:30]])


@app.route("/api/report/<filename>")
def api_report(filename):
    report_path = BASE_DIR / "reports" / filename
    if not report_path.exists():
        return jsonify({"error": "Not found"}), 404
    return report_path.read_text(encoding="utf-8")


@app.route("/api/job/<job_id>/tailor", methods=["POST"])
def tailor_job(job_id):
    """Tailor resume + cover letter for a single job in a background thread."""
    import threading
    session = get_session()
    job = session.get(Job, job_id)
    session.close()
    if not job:
        return jsonify({"error": "Not found"}), 404

    def _run():
        from modules.resume_tailor import tailor_resume
        from modules.cover_letter import generate_cover_letter
        try:
            log_queue.put({"type": "log", "msg": f"Tailoring resume for {job.title} @ {job.company}..."})
            tailor_resume(job)
            log_queue.put({"type": "log", "msg": "Resume tailored successfully."})
            generate_cover_letter(job)
            log_queue.put({"type": "log", "msg": "Cover letter generated."})
            log_queue.put({"type": "done", "msg": "Tailoring complete!"})
        except Exception as e:
            log_queue.put({"type": "error", "msg": f"Tailoring failed: {e}"})

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/job/<job_id>/outreach/preview", methods=["POST"])
def preview_outreach(job_id):
    """Preview the cold email before sending — returns to, subject, body."""
    session = get_session()
    job = session.get(Job, job_id)
    session.close()
    if not job:
        return jsonify({"error": "Not found"}), 404

    try:
        from modules.email_outreach import (
            _extract_domain, _find_contact_on_linkedin,
            _generate_email_patterns, _find_valid_email, _write_cold_email
        )
        domain = _extract_domain(job)
        if not domain:
            return jsonify({"error": "Could not determine company domain"}), 400

        first_name, last_name = _find_contact_on_linkedin(job.company, job.title)
        patterns = _generate_email_patterns(first_name, last_name, domain)
        target_email = _find_valid_email(patterns)

        if not target_email:
            return jsonify({"error": "No email found for this company"}), 400

        subject, body = _write_cold_email(job, first_name)
        contact_name = f"{first_name.capitalize()} {last_name.capitalize()}".strip() if first_name else "HR/Hiring Manager"

        return jsonify({
            "to": target_email,
            "contact_name": contact_name,
            "subject": subject,
            "body": body,
            "has_resume": bool(job.tailored_resume_pdf),
            "company": job.company,
            "job_title": job.title,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/job/<job_id>/outreach/send", methods=["POST"])
def send_outreach(job_id):
    """Actually send the email after user confirms preview."""
    session = get_session()
    job = session.get(Job, job_id)
    session.close()
    if not job:
        return jsonify({"error": "Not found"}), 404

    data = request.json or {}
    to_email  = data.get("to", "")
    subject   = data.get("subject", "")
    body      = data.get("body", "")

    if not to_email or not subject or not body:
        return jsonify({"error": "Missing email fields"}), 400

    def _run():
        from modules.email_outreach import _send_email
        from database.models import ApplicationLog
        from database.db import get_session as _gs
        try:
            log_queue.put({"type": "log", "msg": f"Sending email to {to_email}..."})
            sent = _send_email(to_email, subject, body, job.tailored_resume_pdf or "")
            s2 = _gs()
            if sent:
                s2.add(ApplicationLog(
                    job_id=job_id,
                    event="email_outreach",
                    detail=f"Cold email sent to {to_email} | Subject: {subject}"
                ))
                s2.commit()
                log_queue.put({"type": "done", "msg": f"Email sent to {to_email}!"})
            else:
                log_queue.put({"type": "error", "msg": "Failed to send email. Check EMAIL_PASSWORD in .env"})
            s2.close()
        except Exception as e:
            log_queue.put({"type": "error", "msg": f"Send failed: {e}"})

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/outreach/run", methods=["POST"])
def run_bulk_outreach():
    """Send cold emails to all qualified jobs (max 20)."""
    global pipeline_running
    if pipeline_running:
        return jsonify({"error": "Pipeline already running"}), 409

    def _run():
        global pipeline_running
        pipeline_running = True
        from modules.email_outreach import run_outreach_for_qualified_jobs
        try:
            log_queue.put({"type": "start", "msg": "Starting bulk email outreach..."})
            results = run_outreach_for_qualified_jobs(limit=20)
            sent = sum(1 for r in results if r["sent"])
            log_queue.put({"type": "done", "msg": f"Outreach complete: {sent}/{len(results)} emails sent."})
        except Exception as e:
            log_queue.put({"type": "error", "msg": f"Bulk outreach failed: {e}"})
        finally:
            pipeline_running = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True})


@app.route("/api/download/resume/<job_id>/<fmt>")
def download_resume(job_id, fmt):
    session = get_session()
    job = session.get(Job, job_id)
    session.close()
    if not job:
        return "Not found", 404
    path = job.tailored_resume_pdf if fmt == "pdf" else job.tailored_resume_docx
    if not path or not Path(path).exists():
        return "File not generated yet", 404
    return send_file(path, as_attachment=True)


@app.route("/api/download/cover/<job_id>/<fmt>")
def download_cover(job_id, fmt):
    session = get_session()
    job = session.get(Job, job_id)
    session.close()
    if not job:
        return "Not found", 404
    path = job.cover_letter_pdf if fmt == "pdf" else job.cover_letter_docx
    if not path or not Path(path).exists():
        return "File not generated yet", 404
    return send_file(path, as_attachment=True)


# ── Pipeline runner (background thread + SSE) ─────────────────────────────────

def _run_pipeline_thread(mode: str):
    global pipeline_running
    pipeline_running = True
    log_queue.put({"type": "start", "msg": f"Starting pipeline: {mode}"})

    script = str(BASE_DIR / "main.py")
    args = [sys.executable, script]
    if mode == "discover":
        args.append("--discover-only")
    elif mode == "tailor":
        args.append("--no-apply")
    elif mode == "report":
        args.append("--report-only")
    # mode == "full" → no extra args

    try:
        proc = subprocess.Popen(
            args,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        for line in proc.stdout:
            log_queue.put({"type": "log", "msg": line.rstrip()})
        proc.wait()
        status = "done" if proc.returncode == 0 else "error"
        log_queue.put({"type": status, "msg": f"Pipeline finished (exit {proc.returncode})"})
    except Exception as e:
        log_queue.put({"type": "error", "msg": str(e)})
    finally:
        pipeline_running = False


@app.route("/api/pipeline/run", methods=["POST"])
def run_pipeline():
    global pipeline_running
    if pipeline_running:
        return jsonify({"error": "Pipeline already running"}), 409
    mode = request.json.get("mode", "discover")
    thread = threading.Thread(target=_run_pipeline_thread, args=(mode,), daemon=True)
    thread.start()
    return jsonify({"ok": True, "mode": mode})


@app.route("/api/pipeline/status")
def pipeline_status():
    return jsonify({"running": pipeline_running})


@app.route("/api/pipeline/logs")
def pipeline_logs():
    """Server-Sent Events stream for live pipeline logs."""
    def generate():
        yield "data: {\"type\":\"connected\"}\n\n"
        while True:
            try:
                item = log_queue.get(timeout=30)
                yield f"data: {json.dumps(item)}\n\n"
                if item.get("type") in ("done", "error"):
                    break
            except queue.Empty:
                yield "data: {\"type\":\"ping\"}\n\n"
    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


SETTINGS_PATH = BASE_DIR / "settings.json"

@app.route("/api/settings", methods=["GET"])
def get_settings():
    if SETTINGS_PATH.exists():
        return jsonify(json.loads(SETTINGS_PATH.read_text()))
    return jsonify({})

@app.route("/api/settings", methods=["POST"])
def save_settings():
    data = request.json
    allowed_keys = {"search_keywords", "excluded_seniority", "preferred_seniority",
                    "min_match_score", "locations", "opt_only"}
    clean = {k: v for k, v in data.items() if k in allowed_keys}
    SETTINGS_PATH.write_text(json.dumps(clean, indent=2))
    return jsonify({"ok": True})


if __name__ == "__main__":
    init_db()
    print("\n  Job Application Dashboard")
    print("  Open in browser: http://localhost:5000\n")
    app.run(debug=False, host="0.0.0.0", port=5000, threaded=True)
