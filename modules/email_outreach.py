"""
Email Outreach Module
Finds REAL emails by scraping the company website and Google.
Never guesses fake patterns — only sends to verified real addresses.

Strategy (100% free, real emails only):
1. Get company domain
2. Scrape company website (contact/about/team pages) for real email addresses
3. Google search for real emails if website scraping finds nothing
4. Filter results to HR/recruiting emails
5. AI writes personalized cold email
6. Send via Gmail SMTP with resume attached
7. Track in database
"""

import logging
import re
import smtplib
import time
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests

import config
from database.db import get_session
from database.models import Job, ApplicationLog
from modules.ai_client import generate

logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")

# ── Domain extraction ─────────────────────────────────────────────────────────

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
    "siemens": "siemens.com", "boeing": "boeing.com",
    "jpmorgan": "jpmorgan.com", "goldman": "goldmansachs.com",
    "cisco": "cisco.com", "dell": "dell.com", "hp": "hp.com",
    "qualcomm": "qualcomm.com", "amd": "amd.com", "vmware": "vmware.com",
    "sap": "sap.com", "workday": "workday.com", "servicenow": "servicenow.com",
    "hubspot": "hubspot.com", "zendesk": "zendesk.com", "mongodb": "mongodb.com",
    "databricks": "databricks.com", "openai": "openai.com",
    "winaxis": "winaxis.com",
}

JOB_BOARDS = [
    "linkedin.com", "indeed.com", "glassdoor.com", "monster.com",
    "simplify.jobs", "remotive.com", "jobicy.com", "greenhouse.io",
    "lever.co", "workday.com", "icims.com", "taleo.net",
    "ziprecruiter.com", "dice.com", "careerbuilder.com", "wellfound.com",
]

NOISE_WORDS = {
    "north", "south", "east", "west", "america", "americas", "apac", "emea",
    "global", "worldwide", "international", "inc", "llc", "ltd", "corp", "co",
    "company", "technologies", "technology", "tech", "solutions", "solution",
    "group", "services", "service", "systems", "system", "labs", "laboratory",
    "and", "the", "of", "for", "consulting", "partners", "ventures",
}

# Emails to always skip — not real HR inboxes
SKIP_EMAIL_PATTERNS = [
    "noreply", "no-reply", "donotreply", "do-not-reply", "notifications",
    "support", "help", "info", "contact", "admin", "webmaster", "test",
    "example", "privacy", "legal", "press", "media", "news", "abuse",
    "security", "billing", "sales", "marketing", "feedback",
]

# High-value HR email prefixes — prefer these
HR_PREFIXES = [
    "recruiting", "recruiter", "hr", "humanresources", "talent",
    "talentacquisition", "careers", "jobs", "hiring", "people",
    "staffing", "employment",
]


def _extract_domain(job: Job) -> str:
    """Get the real company domain."""
    # Direct company URL
    try:
        parsed = urlparse(job.url)
        host = parsed.netloc.lower().replace("www.", "")
        if host and not any(b in host for b in JOB_BOARDS):
            return host
    except Exception:
        pass

    company = job.company.strip()

    # Known company table — first word match
    first_word = re.sub(r"[^a-z]", "", company.lower().split()[0]) if company else ""
    if first_word in KNOWN_DOMAINS:
        return KNOWN_DOMAINS[first_word]

    # Strip noise words and build domain candidate
    words = re.sub(r"[^a-z0-9 ]", "", company.lower()).split()
    meaningful = [w for w in words if w not in NOISE_WORDS and len(w) > 1]

    if not meaningful:
        return ""

    # Try shortest meaningful combination first (most likely real domain)
    candidates = []
    candidates.append(f"{meaningful[0]}.com")                          # stefanini.com
    if len(meaningful) >= 2:
        candidates.append(f"{''.join(meaningful[:2])}.com")            # stefaninigroup.com
    candidates.append(f"{''.join(meaningful)}.com")                    # full clean name

    # Verify domain exists via DNS
    for domain in candidates:
        if _domain_exists(domain):
            logger.info("Domain verified: %s", domain)
            return domain

    # Return first candidate even if unverified
    return candidates[0] if candidates else ""


def _domain_exists(domain: str) -> bool:
    """DNS check — does this domain actually exist?"""
    try:
        import socket
        socket.setdefaulttimeout(3)
        socket.gethostbyname(domain)
        return True
    except Exception:
        return False


# ── Real email scraping ───────────────────────────────────────────────────────

def _scrape_emails_from_url(url: str, domain: str) -> list[str]:
    """Fetch a URL and extract all email addresses that belong to domain."""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
        }
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return []
        text = resp.text
        emails = EMAIL_REGEX.findall(text)
        # Only keep emails from this company's domain
        real = [e.lower() for e in emails if e.lower().endswith(f"@{domain}")]
        # Remove noise/system emails
        real = [e for e in real if not any(skip in e.split("@")[0] for skip in SKIP_EMAIL_PATTERNS)]
        return list(set(real))
    except Exception as e:
        logger.debug("Failed to scrape %s: %s", url, e)
        return []


def _scrape_company_website(domain: str) -> list[str]:
    """
    Scrape the company website for real email addresses.
    Checks homepage, /contact, /about, /careers, /team pages.
    """
    emails = []
    pages_to_check = [
        f"https://{domain}",
        f"https://{domain}/contact",
        f"https://{domain}/contact-us",
        f"https://{domain}/about",
        f"https://{domain}/about-us",
        f"https://{domain}/careers",
        f"https://{domain}/jobs",
        f"https://{domain}/team",
        f"https://{domain}/people",
        f"https://www.{domain}/contact",
        f"https://www.{domain}/about",
        f"https://www.{domain}/careers",
    ]

    for page in pages_to_check:
        found = _scrape_emails_from_url(page, domain)
        if found:
            logger.info("Found %d emails on %s: %s", len(found), page, found)
            emails.extend(found)
        if len(emails) >= 5:
            break
        time.sleep(0.5)

    return list(set(emails))


def _google_search_for_emails(company: str, domain: str) -> list[str]:
    """
    Use Google to find real emails for this company.
    Searches: "@company.com" HR recruiter email
    """
    emails = []
    queries = [
        f'"@{domain}" recruiter OR HR OR hiring',
        f'site:{domain} email recruiter OR HR',
        f'"{company}" recruiter email "@{domain}"',
    ]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    }

    for query in queries:
        try:
            url = f"https://www.google.com/search?q={requests.utils.quote(query)}&num=10"
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code == 200:
                found = EMAIL_REGEX.findall(resp.text)
                real = [e.lower() for e in found if e.lower().endswith(f"@{domain}")]
                real = [e for e in real if not any(skip in e.split("@")[0] for skip in SKIP_EMAIL_PATTERNS)]
                emails.extend(real)
                if emails:
                    logger.info("Google found emails for %s: %s", domain, real)
                    break
            time.sleep(1)
        except Exception as e:
            logger.debug("Google search failed: %s", e)

    return list(set(emails))


def _rank_emails(emails: list[str]) -> list[str]:
    """
    Sort emails by priority:
    1. Personal HR emails (recruiting@, hr@, talent@)
    2. Other company emails
    """
    def score(email):
        local = email.split("@")[0].lower()
        # Highest priority — direct HR/recruiting
        for i, prefix in enumerate(HR_PREFIXES):
            if local == prefix or local.startswith(prefix):
                return i
        return len(HR_PREFIXES) + 1  # Other emails go last

    return sorted(set(emails), key=score)


def find_real_email(job: Job) -> tuple[str, str]:
    """
    Main function: find a REAL email for this company.
    Returns (email, method_used).
    Never returns a guessed/fake email.
    """
    domain = _extract_domain(job)
    if not domain:
        logger.warning("Could not determine domain for %s", job.company)
        return "", "no_domain"

    logger.info("Finding real email for %s (%s)", job.company, domain)

    # Step 1: Scrape company website
    logger.info("Scraping company website...")
    emails = _scrape_company_website(domain)
    if emails:
        ranked = _rank_emails(emails)
        logger.info("Website scraping found: %s", ranked)
        return ranked[0], "website_scrape"

    # Step 2: Google search
    logger.info("Trying Google search...")
    emails = _google_search_for_emails(job.company, domain)
    if emails:
        ranked = _rank_emails(emails)
        logger.info("Google search found: %s", ranked)
        return ranked[0], "google_search"

    # Step 3: Nothing found — return empty, don't guess
    logger.warning("No real email found for %s (%s)", job.company, domain)
    return "", "not_found"


# ── AI email writer ───────────────────────────────────────────────────────────

def _write_cold_email(job: Job, to_email: str) -> tuple[str, str]:
    """AI writes a personalized cold email. Returns (subject, body)."""
    prompt = f"""Write a short, punchy cold email from Kazim Raza to a hiring manager/HR at {job.company}.

ROLE THEY ARE HIRING FOR: {job.title}
SENDING TO: {to_email}
JOB DESCRIPTION: {job.description[:600]}

KAZIM'S PROFILE:
- MS Information Systems, Indiana Institute of Technology (Dec 2026)
- F-1 OPT — available immediately, zero sponsorship cost to employer
- Skills: ReactJS, Angular, Node.js, Python, JavaScript, MongoDB, SQL Server, REST APIs, Spring Boot
- Built Insurance CRM (4 user roles, automated commissions), Application Management System (1,600 users)
- Won 1st place SwagKicks Hackathon
- LinkedIn: linkedin.com/in/rizvi-kazim/ | Email: kazimrizvi1999@gmail.com | Phone: 224-262-0563

INSTRUCTIONS:
- 3 short paragraphs ONLY, total under 150 words
- Para 1: Why you're reaching out + the specific role at {job.company}
- Para 2: Your single most relevant achievement for THIS role
- Para 3: Ask for a 15-min call, mention resume is attached
- Sign off: Best,\\nKazim Raza\\n224-262-0563 | kazimrizvi1999@gmail.com
- Tone: Confident, direct, human — NOT corporate or robotic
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
    """Send via Gmail SMTP with optional resume attached."""
    if not config.EMAIL_SENDER or not config.EMAIL_PASSWORD:
        logger.error("EMAIL_SENDER / EMAIL_PASSWORD not set in .env")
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
            logger.info("Resume attached: %s", resume_pdf_path)

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.EMAIL_SENDER, config.EMAIL_PASSWORD)
            server.send_message(msg)

        logger.info("Email sent to %s", to_email)
        return True
    except Exception as e:
        logger.error("Failed to send to %s: %s", to_email, e)
        return False


# ── Main entry points ─────────────────────────────────────────────────────────

def get_email_preview(job: Job) -> dict:
    """
    Find a real email and generate preview — called before user confirms send.
    Returns full preview dict or error.
    """
    email, method = find_real_email(job)

    if not email:
        return {
            "error": f"Could not find a real email address for {job.company}. "
                     f"The system only sends to verified real emails — not guesses. "
                     f"Try visiting {job.company}'s website manually to find HR contact."
        }

    subject, body = _write_cold_email(job, email)

    return {
        "to": email,
        "method": method,
        "subject": subject,
        "body": body,
        "company": job.company,
        "job_title": job.title,
        "has_resume": bool(job.tailored_resume_pdf),
        "contact_name": "",
    }


def send_outreach_email(job: Job) -> dict:
    """Full pipeline: find real email → send. Used for bulk outreach."""
    result = {"job_id": job.job_id, "company": job.company, "email_found": "", "sent": False, "error": ""}

    preview = get_email_preview(job)
    if "error" in preview:
        result["error"] = preview["error"]
        return result

    sent = _send_email(preview["to"], preview["subject"], preview["body"], job.tailored_resume_pdf or "")
    result["email_found"] = preview["to"]
    result["sent"] = sent

    session = get_session()
    try:
        session.add(ApplicationLog(
            job_id=job.job_id,
            event="email_outreach",
            detail=f"Email {'sent' if sent else 'FAILED'} to {preview['to']} | Method: {preview['method']}"
        ))
        session.commit()
    finally:
        session.close()

    return result


def run_outreach_for_qualified_jobs(limit: int = 20) -> list[dict]:
    """Bulk outreach — send to top N qualified jobs."""
    session = get_session()
    jobs = (
        session.query(Job)
        .filter(Job.status == "qualified")
        .filter(Job.opt_compatible == True)
        .order_by(Job.match_score.desc())
        .limit(limit)
        .all()
    )
    session.close()

    results = []
    for i, job in enumerate(jobs):
        logger.info("[%d/%d] Outreach: %s @ %s", i + 1, len(jobs), job.title, job.company)
        result = send_outreach_email(job)
        results.append(result)
        time.sleep(3)

    sent_count = sum(1 for r in results if r["sent"])
    logger.info("Outreach done: %d/%d sent", sent_count, len(jobs))
    return results
