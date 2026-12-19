"""
Flask web dashboard for ezApply.

All API routes are protected by @require_auth (Supabase JWT).
Every database query is scoped to the requesting user's user_id.

Background work is dispatched to Celery workers via Redis.
SSE log streaming reads from Redis pub/sub channel "logs:{user_id}".
"""

from sqlalchemy import case, or_
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, date
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, redirect
from sqlalchemy import func

sys.path.insert(0, str(Path(__file__).parent.parent))

from auth.middleware import require_auth, current_user_id
from auth.encryption import encrypt, decrypt
from database.db import get_session, init_db
from database.models import ApplicationLog, Job, UserSettings
from ui.security_headers import apply_security_headers
import config

# ── App setup ─────────────────────────────────────────────────────────────────

app = Flask(__name__)
apply_security_headers(app)

BASE_DIR = Path(__file__).parent.parent


@app.after_request
def _skip_ngrok_warning(response):
    response.headers["ngrok-skip-browser-warning"] = "true"
    return response


# ── Redis helper ──────────────────────────────────────────────────────────────

def _redis():
    import redis, ssl
    kwargs = {"ssl_cert_reqs": ssl.CERT_NONE} if config.REDIS_URL.startswith("rediss://") else {}
    return redis.from_url(config.REDIS_URL, **kwargs)


# ── Serialisation helpers ─────────────────────────────────────────────────────

def _job_to_dict(job: Job) -> dict:
    return {
        "job_id":         job.job_id,
        "title":          job.title,
        "company":        job.company,
        "location":       job.location or "",
        "url":            job.url,
        "source":         job.source or "",
        "match_score":    round(job.match_score or 0),
        "status":         job.status,
        "opt_compatible": job.opt_compatible,
        "opt_flag_reason":job.opt_flag_reason or "",
        "date_posted":    job.date_posted.strftime("%b %d") if job.date_posted else "",
        "date_found":     job.date_found.strftime("%b %d %H:%M") if job.date_found else "",
        "date_found_iso": job.date_found.isoformat() if job.date_found else "",
        "date_posted_iso":job.date_posted.isoformat() if job.date_posted else "",
        "applied_at":     job.applied_at.strftime("%b %d %H:%M") if job.applied_at else "",
        "has_resume":     bool(job.tailored_resume_docx or job.tailored_resume_pdf),
        "has_resume_pdf": bool(job.tailored_resume_pdf and not any(job.tailored_resume_pdf.startswith(p) for p in ("C:\\", "C:/", "/"))),
        "has_cover_letter":bool(job.cover_letter_pdf),
        "skip_reason":    job.skip_reason or "",
        "score_breakdown":json.loads(job.score_breakdown) if job.score_breakdown else {},
        "easy_apply":     job.easy_apply,
    }


def _get_stats(session, user_id: str) -> dict:
    def count(status: str) -> int:
        return session.query(func.count(Job.job_id)).filter(
            Job.user_id == user_id, Job.status == status
        ).scalar() or 0

    return {
        "total":          session.query(func.count(Job.job_id)).filter(Job.user_id == user_id).scalar() or 0,
        "qualified":      count("qualified"),
        "applied":        count("applied"),
        "manual_required":count("manual_required"),
        "skipped":        count("skipped"),
        "pending":        count("pending"),
    }


# ── Auth endpoint ─────────────────────────────────────────────────────────────

@app.route("/api/auth/me")
@require_auth
def auth_me():
    """Verify token and return user_id — used by the frontend on load."""
    return jsonify({"user_id": current_user_id()})


# ── Index ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    init_db()
    return render_template("index.html")


# ── Health / keep-alive ───────────────────────────────────────────────────────

@app.route("/api/health")
def api_health():
    """Public health check. Runs a trivial DB query so a scheduled ping
    counts as Supabase activity and keeps the free project from pausing."""
    from sqlalchemy import text
    session = get_session()
    try:
        session.execute(text("SELECT 1"))
        return jsonify({"status": "ok", "db": "ok"})
    except Exception:
        return jsonify({"status": "error", "db": "unreachable"}), 503
    finally:
        session.close()


# ── Jobs ──────────────────────────────────────────────────────────────────────

@app.route("/api/jobs")
@require_auth
def api_jobs():
    session = get_session()
    uid     = current_user_id()

    jobs = session.query(Job).filter(Job.user_id == uid)\
        .order_by(Job.date_found.desc(), Job.match_score.desc()).all()
    result = [_job_to_dict(j) for j in jobs]
    session.close()
    return jsonify(result)


@app.route("/api/stats")
@require_auth
def api_stats():
    session = get_session()
    stats   = _get_stats(session, current_user_id())
    session.close()
    return jsonify(stats)


@app.route("/api/job/<job_id>")
@require_auth
def api_job_detail(job_id):
    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()

    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404

    logs = session.query(ApplicationLog).filter_by(
        job_id=job_id, user_id=uid
    ).order_by(ApplicationLog.timestamp).all()

    data = _job_to_dict(job)
    data["logs"] = [
        {"event": l.event, "detail": l.detail,
         "time": l.timestamp.strftime("%H:%M:%S") if l.timestamp else ""}
        for l in logs
    ]
    session.close()
    return jsonify(data)


@app.route("/api/job/<job_id>/status", methods=["POST"])
@require_auth
def api_update_status(job_id):
    session    = get_session()
    uid        = current_user_id()
    job        = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    new_status = (request.json or {}).get("status")

    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404

    allowed = {"pending", "qualified", "applied", "manual_required",
               "skipped", "rejected", "interview", "offer", "no_response"}
    if new_status not in allowed:
        session.close()
        return jsonify({"error": "Invalid status"}), 400

    job.status = new_status
    if new_status == "applied":
        job.applied_at = datetime.now(timezone.utc)

    session.add(ApplicationLog(
        job_id=job_id, user_id=uid,
        event=new_status, detail="Manually updated via UI",
    ))
    session.commit()
    session.close()
    return jsonify({"ok": True})


# ── Swipe to apply ────────────────────────────────────────────────────────────
# A job only becomes "approved" through an explicit swipe-right by its owner.
# The apply worker refuses to touch any job that is not "approved".

def _can_auto_apply(url: str) -> bool:
    from modules.ats_apply import detect_ats
    return detect_ats(url or "") is not None


@app.route("/api/swipe/next")
@require_auth
def swipe_next():
    session = get_session()
    uid     = current_user_id()
    # Everything except LinkedIn (those stay in the Jobs table for manual apply).
    # Greenhouse/Lever cards auto-apply; other sites are saved to the manual list.
    base = session.query(Job).filter(Job.user_id == uid, Job.status == "qualified",
                                     ~Job.url.ilike("%linkedin.com%"),
                                     Job.url.ilike("http%"))   # hides legacy rows with a bad URL
    # Auto-apply jobs first (Greenhouse/Lever), then by score.
    auto_first = case((or_(Job.url.ilike("%greenhouse.io%"), Job.url.ilike("%lever.co%")), 0), else_=1)
    jobs = base.order_by(auto_first, Job.match_score.desc(), Job.date_found.desc()).limit(10).all()
    remaining = base.count()
    auto_count = base.filter(or_(Job.url.ilike("%greenhouse.io%"), Job.url.ilike("%lever.co%"))).count()
    queued = session.query(Job).filter(
        Job.user_id == uid, Job.status.in_(["approved", "applying"])).count()
    cards = []
    for j in jobs:
        d = _job_to_dict(j)
        d["auto_apply"] = _can_auto_apply(j.url)
        cards.append(d)
    result = {"jobs": cards, "auto_count": auto_count, "remaining": remaining, "queued": queued}
    session.close()
    return jsonify(result)


@app.route("/api/swipe/<job_id>", methods=["POST"])
@require_auth
def swipe_job(job_id):
    direction = (request.get_json(silent=True) or {}).get("direction")
    if direction not in ("left", "right"):
        return jsonify({"error": "direction must be 'left' or 'right'"}), 400

    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404
    if job.status != "qualified":
        session.close()
        return jsonify({"error": f"Job is '{job.status}', not awaiting a decision"}), 409

    if direction == "left":
        job.status = "skipped"
        job.skip_reason = "Skipped by user swipe"
        session.add(ApplicationLog(job_id=job_id, user_id=uid, event="skipped",
                                   detail="Swiped left"))
        session.commit()
        session.close()
        return jsonify({"ok": True, "queued": False})

    if not _can_auto_apply(job.url):
        # Site the bot can't fill: save it to the manual list, never queue the worker.
        job.status = "manual_required"
        job.skip_reason = "Apply manually — this site isn't supported for auto-apply"
        session.add(ApplicationLog(job_id=job_id, user_id=uid, event="manual_required",
                                   detail="Swiped right on an unsupported site"))
        session.commit()
        session.close()
        return jsonify({"ok": True, "queued": False, "manual": True})

    if not job.tailored_resume_pdf:
        session.close()
        return jsonify({"error": "Tailor a résumé for this job before approving it."}), 409

    job.status = "approved"
    session.add(ApplicationLog(job_id=job_id, user_id=uid, event="approved",
                               detail="Swiped right — approved for automatic apply"))
    session.commit()
    session.close()

    queued = False
    if config.APPLY_WORKER_ENABLED:
        from tasks.pipeline_tasks import apply_job_task
        apply_job_task.apply_async(kwargs={"job_id": job_id, "user_id": uid}, queue="apply")
        queued = True
    return jsonify({"ok": True, "queued": queued})


# ── Application history (what the bot did, and the proof) ─────────────────────

@app.route("/api/applications")
@require_auth
def list_applications():
    session = get_session()
    uid = current_user_id()
    logs = session.query(ApplicationLog).filter(
        ApplicationLog.user_id == uid,
        ApplicationLog.event.in_(["apply_attempt", "apply_screenshot", "apply_questions"]),
    ).order_by(ApplicationLog.timestamp.desc(), ApplicationLog.id.desc()).limit(500).all()
    latest = {}
    for lg in logs:                       # newest first
        rec = latest.setdefault(lg.job_id, {"when": lg.timestamp, "detail": "", "shot": False,
                                            "qs": None, "attempt_id": 0})
        if lg.event == "apply_questions" and rec["qs"] is None:
            rec["qs"] = (lg.id, lg.detail)
        if lg.event == "apply_attempt" and not rec["detail"]:
            rec["detail"], rec["when"], rec["attempt_id"] = lg.detail or "", lg.timestamp, lg.id
        if lg.event == "apply_screenshot":
            rec["shot"] = True
    jobs = {j.job_id: j for j in session.query(Job).filter(
        Job.user_id == uid, Job.job_id.in_(list(latest))).all()} if latest else {}
    out = []
    for jid, rec in latest.items():
        j = jobs.get(jid)
        if not j or not rec["detail"]:
            continue
        notes, _, resume = rec["detail"].partition(" | Résumé sent: ")
        questions = []
        if rec["qs"] and rec["qs"][0] > rec["attempt_id"] and j.status == "manual_required":
            try:
                questions = json.loads(rec["qs"][1])
            except Exception:
                questions = []
        out.append({
            "job_id": jid, "company": j.company, "title": j.title, "url": j.url,
            "status": j.status, "when": rec["when"].isoformat() if rec["when"] else "",
            "notes": notes, "resume": resume, "has_screenshot": rec["shot"],
            "dry_run": "Dry run" in notes,
            "questions": questions,
        })
    out.sort(key=lambda r: r["when"], reverse=True)
    session.close()
    return jsonify({"applications": out, "dry_run_mode": bool(config.APPLY_DRY_RUN)})


@app.route("/api/job/<job_id>/answers", methods=["POST"])
@require_auth
def submit_apply_answers(job_id):
    """Save the user's answers to the questions the bot stopped on, then re-run the application."""
    from modules.ats_apply import _norm_label
    body = request.get_json(silent=True) or {}
    given = body.get("answers") if isinstance(body.get("answers"), dict) else {}
    session = get_session()
    uid = current_user_id()
    job = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    if not job:
        session.close()
        return jsonify({"error": "Not found"}), 404
    if job.status != "manual_required":
        session.close()
        return jsonify({"error": f"Job is '{job.status}', not waiting for answers"}), 409
    if not job.tailored_resume_pdf:
        session.close()
        return jsonify({"error": "Tailor a résumé for this job first."}), 409
    row = session.query(ApplicationLog).filter_by(
        job_id=job_id, user_id=uid, event="apply_questions").order_by(ApplicationLog.id.desc()).first()
    try:
        pending = {_norm_label(q["label"]) for q in json.loads(row.detail)} if row else set()
    except Exception:
        pending = set()
    clean = {}
    for label, value in given.items():
        key = _norm_label(str(label))
        text = str(value).strip()[:2000]
        if key in pending and text:      # only questions the bot actually asked
            clean[key] = text
    if not clean:
        session.close()
        return jsonify({"error": "No answers matched the pending questions."}), 400

    settings = session.get(UserSettings, uid)
    if not settings:
        settings = UserSettings(user_id=uid)
        session.add(settings)
    try:
        data = json.loads(settings.profile_answers) if settings.profile_answers else {}
    except Exception:
        data = {}
    bank = data.get("_bank") if isinstance(data.get("_bank"), dict) else {}
    bank.update(clean)
    if len(bank) > 500:
        bank = dict(list(bank.items())[-500:])
    data["_bank"] = bank
    settings.profile_answers = json.dumps(data)
    job.status = "approved"
    session.add(ApplicationLog(job_id=job_id, user_id=uid, event="approved",
                               detail=f"Answered {len(clean)} question(s) — resumed"))
    session.commit()
    session.close()

    queued = False
    if config.APPLY_WORKER_ENABLED:
        from tasks.pipeline_tasks import apply_job_task
        apply_job_task.apply_async(kwargs={"job_id": job_id, "user_id": uid}, queue="apply")
        queued = True
    return jsonify({"ok": True, "saved": len(clean), "queued": queued})


@app.route("/api/job/<job_id>/apply-screenshot")
@require_auth
def apply_screenshot(job_id):
    session = get_session()
    uid = current_user_id()
    job = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    row = session.query(ApplicationLog).filter_by(
        job_id=job_id, user_id=uid, event="apply_screenshot"
    ).order_by(ApplicationLog.id.desc()).first() if job else None
    session.close()
    if not row:
        return jsonify({"error": "No screenshot for this job"}), 404
    from storage.supabase_storage import resume_signed_url
    return jsonify({"url": resume_signed_url(row.detail, 600)})


# ── Tailoring ─────────────────────────────────────────────────────────────────

@app.route("/api/job/<job_id>/tailor", methods=["POST"])
@require_auth
def tailor_job(job_id):
    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    session.close()

    if not job:
        return jsonify({"error": "Not found"}), 404

    from tasks.pipeline_tasks import tailor_job_task
    tailor_job_task.delay(job_id=job_id, user_id=uid)
    return jsonify({"ok": True})


# ── Email outreach ─────────────────────────────────────────────────────────────

@app.route("/api/job/<job_id>/outreach/preview", methods=["POST"])
@require_auth
def preview_outreach(job_id):
    import concurrent.futures

    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    session.close()

    if not job:
        return jsonify({"error": "Not found"}), 404

    try:
        from modules.email_outreach import get_email_preview
        from auth.user_keys import get_user_keys
        user_keys = get_user_keys(uid)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            try:
                result = ex.submit(get_email_preview, job, user_keys=user_keys).result(timeout=20)
            except concurrent.futures.TimeoutError:
                return jsonify({"error": f"Email search timed out for {job.company}."}), 400
        if "error" in result:
            return jsonify(result), 400
        return jsonify(result)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/job/<job_id>/outreach/send", methods=["POST"])
@require_auth
def send_outreach(job_id):
    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    session.close()

    if not job:
        return jsonify({"error": "Not found"}), 404

    data     = request.json or {}
    to_email = data.get("to", "")
    subject  = data.get("subject", "")
    body     = data.get("body", "")

    if not (to_email and subject and body):
        return jsonify({"error": "Missing email fields"}), 400

    from tasks.pipeline_tasks import send_email_task
    send_email_task.delay(
        job_id=job_id,
        user_id=uid,
        to_email=to_email,
        subject=subject,
        body=body,
    )
    return jsonify({"ok": True})


# ── Downloads ─────────────────────────────────────────────────────────────────

def _serve_file(storage_ref: str | None, bucket: str, filename: str | None = None):
    """
    Serve a file by its storage reference.
    - If storage_ref is a Supabase Storage path (no leading /), redirect to signed URL.
    - filename: if provided, appended as ?download=<filename> so the browser saves with that name.
    """
    if not storage_ref:
        return "File not generated yet", 404

    # Reject any local filesystem path — only Supabase Storage keys are valid
    import re as _re
    if _re.match(r'^[A-Za-z]:[/\\]', storage_ref) or storage_ref.startswith('/') or '\\' in storage_ref:
        return jsonify({"error": "File not available — please re-tailor this job"}), 404

    # Supabase Storage path
    if config.SUPABASE_SERVICE_KEY:
        try:
            from storage.supabase_storage import get_signed_url
            url = get_signed_url(bucket, storage_ref, expires_in=300)
            if filename:
                sep = "&" if "?" in url else "?"
                from urllib.parse import quote
                url = f"{url}{sep}download={quote(filename)}"
            return redirect(url)
        except Exception as exc:
            return f"Could not generate download link: {exc}", 500

    return "File not available", 404


def _safe_name(s: str) -> str:
    """Strip special chars for use in a filename."""
    import re as _re
    return _re.sub(r'[^A-Za-z0-9_\-]', '_', (s or "").strip())[:40].strip('_')


@app.route("/api/download/resume/<job_id>/<fmt>")
@require_auth
def download_resume(job_id, fmt):
    from storage.supabase_storage import BUCKET_RESUMES
    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    session.close()

    if not job:
        return "Not found", 404
    ref = job.tailored_resume_pdf if fmt == "pdf" else job.tailored_resume_docx
    ext = "pdf" if fmt == "pdf" else "docx"
    filename = f"Resume_{_safe_name(job.company)}_{_safe_name(job.title)}.{ext}"
    return _serve_file(ref, BUCKET_RESUMES, filename=filename)


@app.route("/api/download/cover/<job_id>/<fmt>")
@require_auth
def download_cover(job_id, fmt):
    from storage.supabase_storage import BUCKET_COVER_LETTERS
    session = get_session()
    uid     = current_user_id()
    job     = session.query(Job).filter_by(job_id=job_id, user_id=uid).first()
    session.close()

    if not job:
        return "Not found", 404
    ref = job.cover_letter_pdf if fmt == "pdf" else job.cover_letter_docx
    ext = "pdf" if fmt == "pdf" else "docx"
    filename = f"CoverLetter_{_safe_name(job.company)}_{_safe_name(job.title)}.{ext}"
    return _serve_file(ref, BUCKET_COVER_LETTERS, filename=filename)


# ── Pipeline runner ───────────────────────────────────────────────────────────

@app.route("/api/pipeline/run", methods=["POST"])
@require_auth
def run_pipeline():
    uid  = current_user_id()
    mode = (request.json or {}).get("mode", "discover")

    # Check that the user has the required API keys set
    from auth.user_keys import get_user_keys
    keys = get_user_keys(uid)
    missing = []
    if mode in ("full", "tailor") and not keys.get("groq_api_key") and not keys.get("gemini_api_key"):
        missing.append("Groq or Gemini API key (for AI resume tailoring)")
    if mode == "full" and not keys.get("rapidapi_key"):
        missing.append("RapidAPI key (for job scraping)")
    if missing:
        return jsonify({
            "error": "Missing API keys",
            "missing": missing,
            "message": "Please add your API keys in the Settings tab before running the pipeline."
        }), 422

    # Check if a pipeline task is already running for this user
    r     = _redis()
    key   = f"pipeline_running:{uid}"
    force = (request.json or {}).get("force", False)
    if r.get(key):
        if force:
            r.delete(key)   # clear stuck lock and proceed
        else:
            return jsonify({"error": "Pipeline already running"}), 409

    r.setex(key, 600, "1")  # auto-expires after 10 min as safety valve

    from tasks.pipeline_tasks import run_pipeline_task
    run_pipeline_task.delay(mode=mode, user_id=uid)
    return jsonify({"ok": True, "mode": mode})


@app.route("/api/pipeline/clear-cache", methods=["POST"])
@require_auth
def clear_scrape_cache():
    """Delete all scrape_cache rows so every source re-scrapes on next Discover run."""
    from database.models import ScrapeCache
    session = get_session()
    try:
        deleted = session.query(ScrapeCache).delete()
        session.commit()
        return jsonify({"ok": True, "deleted": deleted})
    except Exception as e:
        session.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        session.close()


@app.route("/api/pipeline/stop", methods=["POST"])
@require_auth
def stop_pipeline():
    # Publish a stop signal; the task checks for it between subprocess lines
    uid = current_user_id()
    r   = _redis()
    r.publish(f"logs:{uid}", json.dumps({"type": "error", "msg": "Pipeline stopped by user."}))
    r.delete(f"pipeline_running:{uid}")
    return jsonify({"ok": True})


@app.route("/api/pipeline/status")
@require_auth
def pipeline_status():
    uid     = current_user_id()
    running = bool(_redis().get(f"pipeline_running:{uid}"))
    return jsonify({"running": running})


@app.route("/api/pipeline/logs")
@require_auth
def pipeline_logs():
    """SSE stream — subscribes to the Redis pub/sub channel for this user."""
    uid = current_user_id()

    def generate():
        import redis, ssl, time as _time
        kwargs = {"ssl_cert_reqs": ssl.CERT_NONE} if config.REDIS_URL.startswith("rediss://") else {}
        r      = redis.from_url(config.REDIS_URL, **kwargs)
        pubsub = r.pubsub()
        pubsub.subscribe(f"logs:{uid}")
        yield 'data: {"type":"connected"}\n\n'

        try:
            last_heartbeat = _time.time()
            while True:
                # Non-blocking get with 1s timeout so we can send heartbeats
                message = pubsub.get_message(timeout=1.0)
                if message and message["type"] == "message":
                    raw  = message["data"]
                    text = raw.decode() if isinstance(raw, bytes) else raw
                    yield f"data: {text}\n\n"
                    last_heartbeat = _time.time()
                    try:
                        item = json.loads(text)
                        if item.get("type") in ("done", "error"):
                            r2 = redis.from_url(config.REDIS_URL)
                            r2.delete(f"pipeline_running:{uid}")
                            break
                    except json.JSONDecodeError:
                        pass
                # Heartbeat every 10s to keep Render's proxy from killing the connection
                if _time.time() - last_heartbeat > 10:
                    yield ": heartbeat\n\n"
                    last_heartbeat = _time.time()
        except Exception:
            yield 'data: {"type":"error","message":"Log stream disconnected"}\n\n'
        finally:
            try:
                pubsub.unsubscribe()
            except Exception:
                pass

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── Scheduler ─────────────────────────────────────────────────────────────────

_scheduler_proc: subprocess.Popen | None = None


@app.route("/api/scheduler/status")
@require_auth
def scheduler_status():
    global _scheduler_proc
    running = _scheduler_proc is not None and _scheduler_proc.poll() is None
    return jsonify({"running": running})


@app.route("/api/scheduler/start", methods=["POST"])
@require_auth
def scheduler_start():
    global _scheduler_proc
    if _scheduler_proc and _scheduler_proc.poll() is None:
        return jsonify({"ok": True, "msg": "Already running"})
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    _scheduler_proc = subprocess.Popen(
        [sys.executable, str(BASE_DIR / "scheduler.py")],
        cwd=str(BASE_DIR),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", env=env,
    )
    return jsonify({"ok": True})


@app.route("/api/scheduler/stop", methods=["POST"])
@require_auth
def scheduler_stop():
    global _scheduler_proc
    if _scheduler_proc and _scheduler_proc.poll() is None:
        _scheduler_proc.terminate()
        _scheduler_proc = None
    return jsonify({"ok": True})


# ── Stats ─────────────────────────────────────────────────────────────────────

@app.route("/api/stats/applications")
@require_auth
def api_application_stats():
    session    = get_session()
    uid        = current_user_id()
    today_start = datetime.combine(date.today(), datetime.min.time())

    stats = {}
    for s in ("applied", "no_response", "interview", "rejected", "offer"):
        stats[s] = session.query(func.count(Job.job_id)).filter(
            Job.user_id == uid, Job.status == s
        ).scalar() or 0

    stats["today"] = session.query(func.count(Job.job_id)).filter(
        Job.user_id == uid, Job.applied_at >= today_start
    ).scalar() or 0

    session.close()
    return jsonify(stats)


# ── Settings — pipeline ───────────────────────────────────────────────────────

@app.route("/api/settings", methods=["GET"])
@require_auth
def get_settings():
    session = get_session()
    uid     = current_user_id()
    row     = session.get(UserSettings, uid)
    session.close()

    if not row:
        return jsonify({
            "search_keywords": [],
            "min_match_score": config.MIN_MATCH_SCORE,
            "locations":       config.PREFERRED_LOCATIONS,
            "visa_status":     "f1",
        })

    return jsonify({
        "search_keywords": json.loads(row.search_keywords) if row.search_keywords else [],
        "min_match_score": row.min_match_score or config.MIN_MATCH_SCORE,
        "locations":       json.loads(row.locations) if row.locations else config.PREFERRED_LOCATIONS,
        "visa_status":     row.visa_status or "f1",
    })


@app.route("/api/settings", methods=["POST"])
@require_auth
def save_settings():
    session = get_session()
    uid     = current_user_id()
    data    = request.json or {}

    row = session.get(UserSettings, uid)
    if not row:
        row = UserSettings(user_id=uid)
        session.add(row)

    if "search_keywords" in data:
        row.search_keywords = json.dumps(data["search_keywords"])
    if "min_match_score" in data:
        row.min_match_score = int(data["min_match_score"])
    if "locations" in data:
        row.locations = json.dumps(data["locations"])
    if "visa_status" in data:
        row.visa_status = data["visa_status"]

    row.updated_at = datetime.utcnow()
    session.commit()
    session.close()
    return jsonify({"ok": True})


# ── Resume upload ─────────────────────────────────────────────────────────────

@app.route("/api/resume/upload", methods=["POST"])
@require_auth
def upload_resume():
    """Accept PDF or DOCX, parse with AI, store in UserSettings.resume_master."""
    from modules.resume_parser import parse_resume
    from auth.user_keys import get_user_keys

    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Empty filename"}), 400

    ext = f.filename.rsplit(".", 1)[-1].lower()
    if ext not in ("pdf", "docx", "doc"):
        return jsonify({"error": "Only PDF or DOCX files are supported"}), 400

    uid       = current_user_id()
    file_bytes = f.read()

    if len(file_bytes) > 5 * 1024 * 1024:  # 5MB limit
        return jsonify({"error": "File too large (max 5MB)"}), 400

    try:
        user_keys = get_user_keys(uid)
        parsed    = parse_resume(file_bytes, f.filename, user_keys=user_keys)
    except ValueError as e:
        return jsonify({"error": str(e)}), 422
    except Exception as e:
        logger.exception("Resume parse failed for user %s", uid)
        return jsonify({"error": f"Parse failed: {e}"}), 500

    # Save parsed JSON to UserSettings.resume_master
    session = get_session()
    row = session.get(UserSettings, uid)
    if not row:
        row = UserSettings(user_id=uid)
        session.add(row)
    row.resume_master = json.dumps(parsed)
    row.updated_at    = datetime.utcnow()
    session.commit()
    session.close()

    # Also upload raw file to Supabase Storage (resumes bucket) as backup
    try:
        import os as _os
        from supabase import create_client
        _sb = create_client(_os.environ["SUPABASE_URL"], _os.environ["SUPABASE_SERVICE_KEY"])
        storage_path = f"{uid}/resume.{ext}"
        _sb.storage.from_("resumes").upload(
            storage_path, file_bytes,
            {"content-type": f"application/{'pdf' if ext == 'pdf' else 'vnd.openxmlformats-officedocument.wordprocessingml.document'}",
             "upsert": "true"},
        )
    except Exception as e:
        logger.warning("Supabase Storage upload failed (non-fatal): %s", e)

    contact = parsed.get("contact", {})
    return jsonify({
        "ok":   True,
        "name": contact.get("name", ""),
        "skills_count": sum(len(v) for v in parsed.get("skills", {}).values() if isinstance(v, list)),
        "experience_count": len(parsed.get("experience", [])),
    })


_PROFILE_FIELDS = (
    "full_name", "phone", "city", "state", "country", "linkedin", "github", "website",
    "work_authorization", "require_sponsorship", "willing_to_relocate", "willing_onsite", "ethnicity", "home_address", "zip", "gpa", "expected_graduation", "pronouns", "us_citizen", "citizenship_status", "prior_employer", "internship_end", "is_student",
    "school", "degree", "discipline", "edu_start", "edu_end",
    "expected_salary", "start_availability", "gender", "veteran_status", "disability_status",
)


@app.route("/api/profile-answers", methods=["GET"])
@require_auth
def get_profile_answers():
    session = get_session()
    row = session.get(UserSettings, current_user_id())
    session.close()
    data = {}
    if row and row.profile_answers:
        try:
            data = json.loads(row.profile_answers)
        except Exception:
            data = {}
    return jsonify({k: str(data.get(k, "")) for k in _PROFILE_FIELDS})


@app.route("/api/profile-answers", methods=["POST"])
@require_auth
def save_profile_answers():
    body = request.get_json(silent=True) or {}
    clean = {k: str(body.get(k, "")).strip()[:200] for k in _PROFILE_FIELDS if k in body}
    session = get_session()
    uid = current_user_id()
    row = session.get(UserSettings, uid)
    if not row:
        row = UserSettings(user_id=uid)
        session.add(row)
    try:
        existing = json.loads(row.profile_answers) if row.profile_answers else {}
    except Exception:
        existing = {}
    existing.update(clean)
    row.profile_answers = json.dumps(existing)
    session.commit()
    session.close()
    return jsonify({"ok": True})


@app.route("/api/resume/status", methods=["GET"])
@require_auth
def resume_status():
    """Return whether the user has a resume uploaded."""
    session = get_session()
    uid = current_user_id()
    row = session.get(UserSettings, uid)
    session.close()
    has_resume = bool(row and row.resume_master)
    name = ""
    if has_resume:
        try:
            data = json.loads(row.resume_master)
            name = data.get("contact", {}).get("name", "")
        except Exception:
            pass
    return jsonify({"has_resume": has_resume, "name": name})


# ── Settings — API keys (per-user) ────────────────────────────────────────────

@app.route("/api/settings/keys", methods=["GET"])
@require_auth
def get_api_keys():
    """Return which keys are set (never return decrypted values to the client)."""
    session = get_session()
    uid     = current_user_id()
    row     = session.get(UserSettings, uid)
    session.close()

    def _is_set(val) -> bool:
        return bool(val and val.strip())

    if not row:
        return jsonify({
            "groq_api_key":   False,
            "gemini_api_key": False,
            "ai_provider":    config.AI_PROVIDER,
            "email_sender":   "",
            "email_password": False,
            "smtp_host":      config.SMTP_HOST,
            "smtp_port":      config.SMTP_PORT,
            "hunter_api_key": False,
            "rapidapi_key":   False,
        })

    return jsonify({
        "groq_api_key":   _is_set(row.groq_api_key),
        "gemini_api_key": _is_set(row.gemini_api_key),
        "ai_provider":    row.ai_provider or config.AI_PROVIDER,
        "email_sender":   row.email_sender or "",
        "email_password": _is_set(row.email_password),
        "smtp_host":      row.smtp_host or config.SMTP_HOST,
        "smtp_port":      row.smtp_port or config.SMTP_PORT,
        "hunter_api_key": _is_set(row.hunter_api_key),
        "rapidapi_key":   _is_set(row.rapidapi_key),
    })


@app.route("/api/settings/keys", methods=["POST"])
@require_auth
def save_api_keys():
    """
    Save per-user API keys (encrypted).
    Send only the fields you want to update; omit fields to leave them unchanged.
    Send an empty string "" to clear a key.
    """
    session = get_session()
    uid     = current_user_id()
    data    = request.json or {}

    row = session.get(UserSettings, uid)
    if not row:
        row = UserSettings(user_id=uid)
        session.add(row)

    # Encrypted fields
    for field in ("groq_api_key", "gemini_api_key", "email_password",
                  "hunter_api_key", "rapidapi_key"):
        if field in data:
            val = data[field]
            row.__setattr__(field, encrypt(val) if val else None)

    # Plaintext fields
    if "ai_provider" in data:
        if data["ai_provider"] in ("groq", "gemini", "claude"):
            row.ai_provider = data["ai_provider"]
    if "email_sender" in data:
        row.email_sender = data["email_sender"] or None
    if "smtp_host" in data:
        row.smtp_host = data["smtp_host"] or config.SMTP_HOST
    if "smtp_port" in data:
        try:
            row.smtp_port = int(data["smtp_port"])
        except (TypeError, ValueError):
            pass

    row.updated_at = datetime.utcnow()
    session.commit()
    session.close()
    return jsonify({"ok": True})


# ── Reports ───────────────────────────────────────────────────────────────────

@app.route("/api/reports")
@require_auth
def api_reports():
    files = sorted((BASE_DIR / "reports").glob("report_*.md"), reverse=True)
    return jsonify([f.name for f in files[:30]])


@app.route("/api/report/<filename>")
@require_auth
def api_report(filename):
    path = BASE_DIR / "reports" / filename
    if not path.exists():
        return jsonify({"error": "Not found"}), 404
    return path.read_text(encoding="utf-8")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    print("\n  ezApply Dashboard")
    print("  Local:  http://localhost:5000\n")
    app.run(debug=True, host="0.0.0.0", port=5000, threaded=True, use_reloader=False)
