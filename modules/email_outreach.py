"""
Email Outreach Module
Finds REAL verified emails using Hunter.io + Apollo.io APIs (both free tier).
Falls back to website scraping if APIs find nothing.

Free tiers:
- Hunter.io: 25 searches/month free
- Apollo.io: 50 searches/month free
"""

import logging
import re
import smtplib
import time
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import urlparse

import requests

import config
from database.db import get_session
from database.models import Job, ApplicationLog
from modules.ai_client import generate

logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

JOB_BOARDS = [
    "linkedin.com", "indeed.com", "glassdoor.com", "monster.com",
    "simplify.jobs", "remotive.com", "jobicy.com", "greenhouse.io",
    "lever.co", "workday.com", "icims.com", "taleo.net",
    "ziprecruiter.com", "dice.com", "careerbuilder.com",
]

NOISE_WORDS = {
    "north", "south", "east", "west", "america", "americas", "apac", "emea",
    "global", "worldwide", "international", "inc", "llc", "ltd", "corp", "co",
    "company", "technologies", "technology", "tech", "solutions", "solution",
    "group", "services", "service", "systems", "system", "labs", "laboratory",
    "and", "the", "of", "for", "consulting", "partners", "ventures",
}

KNOWN_DOMAINS = {
    "adobe": "adobe.com", "amazon": "amazon.com", "apple": "apple.com",
    "google": "google.com", "alphabet": "google.com", "meta": "meta.com",
    "microsoft": "microsoft.com", "netflix": "netflix.com", "nvidia": "nvidia.com",
    "oracle": "oracle.com", "salesforce": "salesforce.com", "ibm": "ibm.com",
    "intel": "intel.com", "uber": "uber.com", "lyft": "lyft.com",
    "airbnb": "airbnb.com", "stripe": "stripe.com", "shopify": "shopify.com",
    "spotify": "spotify.com", "slack": "slack.com", "zoom": "zoom.us",
    "dropbox": "dropbox.com", "atlassian": "atlassian.com", "paypal": "paypal.com",
    "twilio": "twilio.com", "datadog": "datadoghq.com", "snowflake": "snowflake.com",
    "palantir": "palantir.com", "crowdstrike": "crowdstrike.com",
    "deloitte": "deloitte.com", "accenture": "accenture.com",
    "cognizant": "cognizant.com", "infosys": "infosys.com",
    "wipro": "wipro.com", "capgemini": "capgemini.com",
    "pwc": "pwc.com", "kpmg": "kpmg.com", "ey": "ey.com",
    "stefanini": "stefanini.com", "bosch": "bosch.com",
    "cisco": "cisco.com", "dell": "dell.com", "hp": "hp.com",
    "qualcomm": "qualcomm.com", "amd": "amd.com", "sap": "sap.com",
    "servicenow": "servicenow.com", "hubspot": "hubspot.com",
    "mongodb": "mongodb.com", "databricks": "databricks.com",
    "openai": "openai.com", "anthropic": "anthropic.com",
}

HR_KEYWORDS = [
    "recruit", "hr", "human", "talent", "career", "hiring", "people",
    "staffing", "employment", "workforce",
]

SKIP_PREFIXES = [
    "noreply", "no-reply", "donotreply", "support", "help", "admin",
    "webmaster", "test", "privacy", "legal", "press", "abuse", "security",
    "billing", "sales", "marketing", "feedback", "info", "contact",
]


# ── Domain extraction ─────────────────────────────────────────────────────────

def _extract_domain(job: Job) -> str:
    """Get company domain from URL or company name."""
    try:
        parsed = urlparse(job.url)
        host = parsed.netloc.lower().replace("www.", "")
        if host and not any(b in host for b in JOB_BOARDS):
            return host
    except Exception:
        pass

    company = job.company.strip()
    first_word = re.sub(r"[^a-z]", "", company.lower().split()[0]) if company else ""
    if first_word in KNOWN_DOMAINS:
        return KNOWN_DOMAINS[first_word]

    words = re.sub(r"[^a-z0-9 ]", "", company.lower()).split()
    meaningful = [w for w in words if w not in NOISE_WORDS and len(w) > 1]
    if not meaningful:
        return ""

    # Try single first word first, then combined
    candidates = [f"{meaningful[0]}.com"]
    if len(meaningful) >= 2:
        candidates.append(f"{''.join(meaningful[:2])}.com")
    candidates.append(f"{''.join(meaningful)}.com")

    for domain in candidates:
        if _domain_exists(domain):
            return domain

    return candidates[0] if candidates else ""


def _domain_exists(domain: str) -> bool:
    try:
        import socket
        socket.setdefaulttimeout(3)
        socket.gethostbyname(domain)
        return True
    except Exception:
        return False


# ── Method 1: Hunter.io API (best free tool, 25/month) ───────────────────────

def _hunter_find_email(domain: str, company: str) -> list[dict]:
    """
    Hunter.io domain search — returns all known emails for a domain.
    Free: 25 searches/month. Sign up at hunter.io
    """
    api_key = getattr(config, "HUNTER_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        logger.info("Hunter.io API key not set — skipping")
        return []

    try:
        url = "https://api.hunter.io/v2/domain-search"
        params = {
            "domain": domain,
            "api_key": api_key,
            "limit": 10,
            "type": "personal",
        }
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()

        if resp.status_code != 200:
            logger.warning("Hunter.io error: %s", data.get("errors", resp.status_code))
            return []

        emails_data = data.get("data", {}).get("emails", [])
        results = []
        for e in emails_data:
            email = e.get("value", "")
            confidence = e.get("confidence", 0)
            first = e.get("first_name", "")
            last = e.get("last_name", "")
            position = e.get("position", "")
            if email and confidence >= 50:
                results.append({
                    "email": email.lower(),
                    "confidence": confidence,
                    "name": f"{first} {last}".strip(),
                    "position": position,
                    "source": "hunter.io",
                })

        logger.info("Hunter.io found %d emails for %s", len(results), domain)
        return results

    except Exception as e:
        logger.warning("Hunter.io failed: %s", e)
        return []


# ── Method 2: Apollo.io API (50/month free) ───────────────────────────────────

def _apollo_find_email(company: str, domain: str) -> list[dict]:
    """
    Apollo.io people search — finds HR/recruiters at the company.
    Free: 50 searches/month. Sign up at apollo.io
    """
    api_key = getattr(config, "APOLLO_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        logger.info("Apollo.io API key not set — skipping")
        return []

    try:
        url = "https://api.apollo.io/v1/mixed_people/search"
        headers = {
            "Content-Type": "application/json",
            "Cache-Control": "no-cache",
            "X-Api-Key": api_key,
        }
        payload = {
            "q_organization_domains": domain,
            "page": 1,
            "per_page": 10,
            "person_titles": [
                "recruiter", "talent acquisition", "HR manager",
                "hiring manager", "human resources", "people operations",
                "technical recruiter", "engineering manager",
            ],
        }
        resp = requests.post(url, json=payload, headers=headers, timeout=10)
        data = resp.json()

        if resp.status_code != 200:
            logger.warning("Apollo.io error %d: %s", resp.status_code, data)
            return []

        results = []
        for person in data.get("people", []):
            email = person.get("email", "")
            if not email or email == "email_not_unlocked@domain.com":
                continue
            results.append({
                "email": email.lower(),
                "confidence": 90,
                "name": person.get("name", ""),
                "position": person.get("title", ""),
                "source": "apollo.io",
            })

        logger.info("Apollo.io found %d emails for %s", len(results), company)
        return results

    except Exception as e:
        logger.warning("Apollo.io failed: %s", e)
        return []


# ── Method 3: Scrape company website ─────────────────────────────────────────

def _scrape_website_emails(domain: str) -> list[dict]:
    """Scrape company website pages for real email addresses."""
    pages = [
        f"https://{domain}/contact",
        f"https://{domain}/contact-us",
        f"https://{domain}/about",
        f"https://{domain}/careers",
        f"https://{domain}/jobs",
        f"https://{domain}/team",
        f"https://www.{domain}/contact",
        f"https://www.{domain}/careers",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    }

    found = []
    for page in pages:
        try:
            resp = requests.get(page, headers=headers, timeout=8)
            if resp.status_code != 200:
                continue
            emails = EMAIL_REGEX.findall(resp.text)
            for e in emails:
                e = e.lower()
                if not e.endswith(f"@{domain}"):
                    continue
                local = e.split("@")[0]
                if any(s in local for s in SKIP_PREFIXES):
                    continue
                found.append({
                    "email": e,
                    "confidence": 70,
                    "name": "",
                    "position": "",
                    "source": "website",
                })
            if found:
                break
            time.sleep(0.5)
        except Exception:
            continue

    return found


# ── Rank and pick best email ──────────────────────────────────────────────────

def _pick_best_email(candidates: list[dict]) -> dict:
    """Pick the best email — prefer HR/recruiting roles, highest confidence."""
    if not candidates:
        return {}

    def score(c):
        pos = (c.get("position") or "").lower()
        email_local = c["email"].split("@")[0].lower()
        hr_score = sum(1 for kw in HR_KEYWORDS if kw in pos or kw in email_local)
        return (hr_score * 100) + c.get("confidence", 0)

    return max(candidates, key=score)


# ── Main: find real email ─────────────────────────────────────────────────────

def find_real_email(job: Job) -> tuple[str, str, str]:
    """
    Find a real verified email for this job's company.
    Returns (email, name, method) or ("", "", "not_found")
    """
    domain = _extract_domain(job)
    if not domain:
        return "", "", "no_domain"

    logger.info("Finding email for %s (%s)", job.company, domain)
    all_candidates = []

    # Method 1: Hunter.io (best)
    hunter_results = _hunter_find_email(domain, job.company)
    all_candidates.extend(hunter_results)
    if hunter_results:
        logger.info("Hunter.io found results — using best match")

    # Method 2: Apollo.io
    if not all_candidates:
        apollo_results = _apollo_find_email(job.company, domain)
        all_candidates.extend(apollo_results)

    # Method 3: Website scraping (last resort)
    if not all_candidates:
        logger.info("APIs found nothing — scraping website")
        web_results = _scrape_website_emails(domain)
        all_candidates.extend(web_results)

    if not all_candidates:
        logger.warning("No email found for %s", job.company)
        return "", "", "not_found"

    best = _pick_best_email(all_candidates)
    logger.info("Best email: %s (%s) via %s", best["email"], best.get("position", ""), best.get("source"))
    return best["email"], best.get("name", ""), best.get("source", "")


# ── AI email writer ───────────────────────────────────────────────────────────

def _write_cold_email(job: Job, contact_name: str) -> tuple[str, str]:
    greeting = f"Hi {contact_name.split()[0].capitalize()}," if contact_name else "Hi,"

    prompt = f"""Write a short punchy cold email from Kazim Raza to a hiring manager/HR at {job.company}.

ROLE: {job.title}
JOB DESCRIPTION: {job.description[:600]}

KAZIM'S PROFILE:
- MS Information Systems, Indiana Institute of Technology (Dec 2026)
- F-1 OPT — available immediately, zero sponsorship cost
- Skills: ReactJS, Angular, Node.js, Python, JavaScript, MongoDB, SQL Server, REST APIs
- Built Insurance CRM (4 user roles, automated commissions), App Management System (1,600 users)
- Won 1st place SwagKicks Hackathon
- LinkedIn: linkedin.com/in/rizvi-kazim/ | 224-262-0563 | kazimrizvi1999@gmail.com

INSTRUCTIONS:
- Start with: "{greeting}"
- 3 short paragraphs, under 150 words total
- Para 1: Why reaching out + specific role at {job.company}
- Para 2: Single most relevant achievement for THIS role
- Para 3: Ask for 15-min call, mention resume attached
- Sign off: Best,\\nKazim Raza\\n224-262-0563 | kazimrizvi1999@gmail.com
- Tone: Confident, direct, human
- No bullet points, no "I hope this email finds you well"

Format EXACTLY as:
SUBJECT: <subject line>
BODY:
<email body>"""

    response = generate(prompt, max_tokens=400)
    subject = f"{job.title} — Kazim Raza (OPT, Available Now)"
    body = response

    if "SUBJECT:" in response:
        lines = response.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("SUBJECT:"):
                subject = line.replace("SUBJECT:", "").strip()
            if line.strip() == "BODY:":
                body = "\n".join(lines[i + 1:]).strip()
                break

    return subject, body


# ── Email sender ──────────────────────────────────────────────────────────────

def _send_email(to_email: str, subject: str, body: str, resume_pdf_path: str = "") -> bool:
    if not config.EMAIL_SENDER or not config.EMAIL_PASSWORD:
        logger.error("EMAIL_SENDER / EMAIL_PASSWORD not set")
        return False
    try:
        msg = MIMEMultipart()
        msg["From"] = config.EMAIL_SENDER
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))

        if resume_pdf_path and Path(resume_pdf_path).exists():
            with open(resume_pdf_path, "rb") as f:
                att = MIMEApplication(f.read(), _subtype="pdf")
                att.add_header("Content-Disposition", "attachment", filename="Kazim_Raza_Resume.pdf")
                msg.attach(att)

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.EMAIL_SENDER, config.EMAIL_PASSWORD)
            server.send_message(msg)

        logger.info("Email sent to %s", to_email)
        return True
    except Exception as e:
        logger.error("Send failed to %s: %s", to_email, e)
        return False


# ── Preview + Send ────────────────────────────────────────────────────────────

def get_email_preview(job: Job) -> dict:
    """Find real email + generate preview for user to review before sending."""
    email, name, method = find_real_email(job)

    if not email:
        hunter_set = bool(getattr(config, "HUNTER_API_KEY", ""))
        apollo_set = bool(getattr(config, "APOLLO_API_KEY", ""))
        if not hunter_set and not apollo_set:
            return {
                "error": "Hunter.io and Apollo.io API keys are not set. "
                         "Add HUNTER_API_KEY and APOLLO_API_KEY to your .env file. "
                         "Both are FREE — hunter.io (25/month) and apollo.io (50/month)."
            }
        return {
            "error": f"No email found for {job.company}. "
                     f"Their website has no public email and they are not in Hunter.io/Apollo.io databases."
        }

    subject, body = _write_cold_email(job, name)

    return {
        "to": email,
        "contact_name": name or "HR / Hiring Manager",
        "method": method,
        "subject": subject,
        "body": body,
        "company": job.company,
        "job_title": job.title,
        "has_resume": bool(job.tailored_resume_pdf),
    }


def send_outreach_email(job: Job) -> dict:
    result = {"job_id": job.job_id, "company": job.company,
              "email_found": "", "sent": False, "error": ""}
    preview = get_email_preview(job)
    if "error" in preview:
        result["error"] = preview["error"]
        return result

    sent = _send_email(preview["to"], preview["subject"], preview["body"],
                       job.tailored_resume_pdf or "")
    result["email_found"] = preview["to"]
    result["sent"] = sent

    session = get_session()
    try:
        session.add(ApplicationLog(
            job_id=job.job_id, event="email_outreach",
            detail=f"Email {'sent' if sent else 'FAILED'} to {preview['to']} via {preview['method']}"
        ))
        session.commit()
    finally:
        session.close()

    return result


def run_outreach_for_qualified_jobs(limit: int = 20) -> list[dict]:
    session = get_session()
    jobs = (
        session.query(Job)
        .filter(Job.status == "qualified")
        .filter(Job.opt_compatible == True)
        .order_by(Job.match_score.desc())
        .limit(limit).all()
    )
    session.close()
    results = []
    for i, job in enumerate(jobs):
        logger.info("[%d/%d] %s @ %s", i + 1, len(jobs), job.title, job.company)
        results.append(send_outreach_email(job))
        time.sleep(3)
    return results
