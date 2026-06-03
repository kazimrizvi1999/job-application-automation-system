"""
Email Outreach Module
Finds HR/Manager emails for each job, writes a personalized cold email with AI,
attaches the tailored resume PDF, and sends it via Gmail SMTP.

Strategy (100% free):
1. Scrape company domain from job URL
2. Scrape LinkedIn for HR/Manager name at the company
3. Auto-generate email pattern guesses (firstname@domain, etc.)
4. Verify which email is valid via SMTP check
5. AI writes a personalized cold email (Groq/Gemini — already in your stack)
6. Send via Gmail SMTP with resume attached
7. Track everything in the database
"""

import logging
import re
import smtplib
import socket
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

# ── Domain extraction ─────────────────────────────────────────────────────────

def _domain_exists(domain: str) -> bool:
    """Check if a domain actually exists via DNS lookup."""
    try:
        import dns.resolver
        dns.resolver.resolve(domain, "A")
        return True
    except Exception:
        try:
            import socket
            socket.gethostbyname(domain)
            return True
        except Exception:
            return False


def _extract_domain(job: Job) -> str:
    """Extract company domain from job URL or guess from company name.
    Verifies the domain actually exists before returning it."""

    # Step 1: Try direct company URL (not a job board)
    try:
        parsed = urlparse(job.url)
        host = parsed.netloc.lower()
        job_boards = [
            "linkedin.com", "indeed.com", "glassdoor.com", "monster.com",
            "simplify.jobs", "remotive.com", "jobicy.com", "greenhouse.io",
            "lever.co", "workday.com", "icims.com", "taleo.net",
            "ziprecruiter.com", "dice.com", "careerbuilder.com",
        ]
        if not any(board in host for board in job_boards):
            domain = re.sub(r"^www\.", "", host)
            if domain and "." in domain:
                return domain
    except Exception:
        pass

    company = job.company.strip()

    # Step 2: Known company → domain lookup table
    known = {
        "adobe": "adobe.com", "amazon": "amazon.com", "apple": "apple.com",
        "google": "google.com", "alphabet": "google.com", "meta": "meta.com",
        "microsoft": "microsoft.com", "netflix": "netflix.com",
        "nvidia": "nvidia.com", "oracle": "oracle.com",
        "salesforce": "salesforce.com", "ibm": "ibm.com", "intel": "intel.com",
        "twitter": "twitter.com", "uber": "uber.com", "lyft": "lyft.com",
        "airbnb": "airbnb.com", "stripe": "stripe.com", "shopify": "shopify.com",
        "spotify": "spotify.com", "slack": "slack.com", "zoom": "zoom.us",
        "dropbox": "dropbox.com", "atlassian": "atlassian.com",
        "paypal": "paypal.com", "square": "squareup.com", "twilio": "twilio.com",
        "datadog": "datadoghq.com", "snowflake": "snowflake.com",
        "palantir": "palantir.com", "crowdstrike": "crowdstrike.com",
        "deloitte": "deloitte.com", "accenture": "accenture.com",
        "cognizant": "cognizant.com", "infosys": "infosys.com",
        "wipro": "wipro.com", "tcs": "tcs.com", "capgemini": "capgemini.com",
        "pwc": "pwc.com", "kpmg": "kpmg.com", "ey": "ey.com",
        "stefanini": "stefanini.com", "bosch": "bosch.com",
        "siemens": "siemens.com", "ge": "ge.com", "boeing": "boeing.com",
        "lockheed": "lmco.com", "raytheon": "rtx.com",
        "jpmorgan": "jpmorgan.com", "chase": "jpmorganchase.com",
        "goldman": "goldmansachs.com", "morgan": "morganstanley.com",
        "citibank": "citi.com", "citi": "citi.com", "wellsfargo": "wellsfargo.com",
        "bofa": "bankofamerica.com", "bankofamerica": "bankofamerica.com",
        "walmart": "walmart.com", "target": "target.com", "costco": "costco.com",
        "fedex": "fedex.com", "ups": "ups.com", "usps": "usps.com",
        "dell": "dell.com", "hp": "hp.com", "cisco": "cisco.com",
        "qualcomm": "qualcomm.com", "amd": "amd.com", "arm": "arm.com",
        "vmware": "vmware.com", "sap": "sap.com", "workday": "workday.com",
        "servicenow": "servicenow.com", "hubspot": "hubspot.com",
        "zendesk": "zendesk.com", "mongodb": "mongodb.com",
        "databricks": "databricks.com", "openai": "openai.com",
        "anthropic": "anthropic.com", "deepmind": "deepmind.com",
    }

    # Match first word of company name
    first_word = re.sub(r"[^a-z]", "", company.lower().split()[0]) if company else ""
    if first_word in known:
        return known[first_word]

    # Also try full cleaned name in known map
    full_clean = re.sub(r"[^a-z]", "", company.lower())
    if full_clean in known:
        return known[full_clean]

    # Step 3: Smart domain guessing — try multiple candidates, verify each
    # Strip noise words
    noise = r"\b(north|south|east|west|america|americas|apac|emea|global|worldwide|international|" \
            r"inc|llc|ltd|corp|co|company|technologies|tech|solutions|group|services|" \
            r"systems|labs|ai|and|the|of|for)\b"

    cleaned = re.sub(noise, "", company, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^a-z0-9]", "", cleaned.lower()).strip()

    # Also try just the first meaningful word of the original company name
    words = re.sub(r"[^a-z0-9 ]", "", company.lower()).split()
    first_meaningful = next(
        (w for w in words if w not in ["the", "a", "an", "of", "and", "inc", "llc", "ltd", "corp"]),
        ""
    )

    candidates = []
    if cleaned:
        candidates.append(f"{cleaned}.com")
    if first_meaningful and first_meaningful != cleaned:
        candidates.append(f"{first_meaningful}.com")

    # Verify each candidate domain actually exists
    for domain in candidates:
        logger.info("Checking domain exists: %s", domain)
        if _domain_exists(domain):
            logger.info("Domain verified: %s", domain)
            return domain

    # Return first candidate even if unverified (let email bounce rather than give up)
    if candidates:
        logger.warning("Could not verify domain, using best guess: %s", candidates[0])
        return candidates[0]

    return ""


# ── LinkedIn HR/Manager scraper ───────────────────────────────────────────────

def _find_contact_on_linkedin(company: str, job_title: str) -> tuple[str, str]:
    """
    Search LinkedIn for HR or hiring manager at the company.
    Returns (first_name, last_name) or ("", "").
    """
    try:
        from playwright.sync_api import sync_playwright

        # Search for HR/recruiter/manager at the company
        search_terms = [
            f"HR recruiter {company}",
            f"hiring manager {company} {job_title}",
            f"talent acquisition {company}",
        ]

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ))

            for term in search_terms:
                try:
                    url = f"https://www.linkedin.com/search/results/people/?keywords={requests.utils.quote(term)}&origin=GLOBAL_SEARCH_HEADER"
                    page.goto(url, timeout=20000)
                    page.wait_for_timeout(2000)

                    # Get first result name
                    name_el = page.query_selector("span.entity-result__title-text a span[aria-hidden='true']")
                    if not name_el:
                        name_el = page.query_selector(".entity-result__title-text")
                    if name_el:
                        full_name = name_el.inner_text().strip()
                        parts = full_name.split()
                        if len(parts) >= 2:
                            browser.close()
                            logger.info("Found contact on LinkedIn: %s", full_name)
                            return parts[0].lower(), parts[-1].lower()
                except Exception:
                    continue

            browser.close()
    except Exception as e:
        logger.warning("LinkedIn contact search failed for %s: %s", company, e)

    return "", ""


# ── Email pattern generator ───────────────────────────────────────────────────

def _generate_email_patterns(first: str, last: str, domain: str) -> list[str]:
    """Generate common corporate email patterns.
    Always returns generic HR patterns even if name is unknown."""
    if not domain:
        return []

    # Generic HR/recruiting emails — always included
    patterns = [
        f"hr@{domain}",
        f"recruiting@{domain}",
        f"careers@{domain}",
        f"talent@{domain}",
        f"jobs@{domain}",
        f"hiring@{domain}",
        f"recruiter@{domain}",
        f"staffing@{domain}",
        f"people@{domain}",
        f"talentacquisition@{domain}",
    ]

    # Add personal patterns if we have a name
    if first and last:
        f = re.sub(r"[^a-z]", "", first.lower())
        l = re.sub(r"[^a-z]", "", last.lower())
        if f and l:
            personal = [
                f"{f}@{domain}",
                f"{f}.{l}@{domain}",
                f"{f}{l}@{domain}",
                f"{f[0]}{l}@{domain}",
                f"{f}_{l}@{domain}",
                f"{f[0]}.{l}@{domain}",
                f"{l}.{f}@{domain}",
            ]
            # Put personal patterns first — more targeted
            patterns = personal + patterns

    return patterns


# ── SMTP email verifier ───────────────────────────────────────────────────────

def _verify_email_smtp(email: str, timeout: int = 5) -> bool:
    """
    Verify email exists via SMTP handshake (free, no API needed).
    Returns True if the email server accepts it.
    """
    try:
        domain = email.split("@")[1]

        # Get MX record
        import dns.resolver
        mx_records = dns.resolver.resolve(domain, "MX")
        mx_host = str(sorted(mx_records, key=lambda r: r.preference)[0].exchange).rstrip(".")

        # SMTP check
        with smtplib.SMTP(timeout=timeout) as smtp:
            smtp.connect(mx_host, 25)
            smtp.helo("verify.com")
            smtp.mail("verify@verify.com")
            code, _ = smtp.rcpt(email)
            return code == 250

    except Exception:
        return False


def _find_valid_email(patterns: list[str]) -> str:
    """
    Try SMTP verification first. If that fails (most corporate servers block it),
    fall back to best-guess pattern. Always returns something if patterns exist.
    """
    if not patterns:
        return ""

    # Try SMTP verification (works on ~30% of servers)
    for email in patterns[:5]:  # Only check first 5 to save time
        try:
            logger.info("SMTP checking: %s", email)
            if _verify_email_smtp(email):
                logger.info("SMTP verified: %s", email)
                return email
        except Exception:
            pass
        time.sleep(0.3)

    # SMTP failed or blocked — use best-guess fallback
    # Priority: personal email > hr@ > recruiting@ > careers@ > first pattern
    logger.info("SMTP verification inconclusive — using best-guess pattern")

    # If we have a personal email (firstname.lastname@), prefer it
    for email in patterns:
        local = email.split("@")[0]
        if "." in local or (local.isalpha() and len(local) > 5):
            logger.info("Best guess (personal): %s", email)
            return email

    # Fall back to hr@ or recruiting@
    for email in patterns:
        if any(email.startswith(p) for p in ["hr@", "recruiting@", "careers@", "talent@"]):
            logger.info("Best guess (generic HR): %s", email)
            return email

    # Last resort — return first pattern
    logger.info("Best guess (first pattern): %s", patterns[0])
    return patterns[0]


# ── AI email writer ───────────────────────────────────────────────────────────

def _write_cold_email(job: Job, contact_name: str) -> tuple[str, str]:
    """
    Use AI to write a personalized cold email.
    Returns (subject, body).
    """
    greeting = f"Hi {contact_name.capitalize()}," if contact_name else "Hi,"

    prompt = f"""Write a short, punchy cold email from Kazim Raza to a hiring manager/HR at {job.company}.

ROLE THEY'RE HIRING FOR: {job.title}
JOB DESCRIPTION SNIPPET: {job.description[:600]}

KAZIM'S PROFILE:
- MS Information Systems, Indiana Institute of Technology (Dec 2026)
- F-1 OPT — available immediately, zero sponsorship cost
- Skills: ReactJS, Angular, Node.js, Python, JavaScript, MongoDB, SQL Server, REST APIs
- Built Insurance CRM (4 user roles, automated commissions), Application Management System (1,600 users)
- Won 1st place SwagKicks Hackathon
- LinkedIn: linkedin.com/in/rizvi-kazim/
- Email: kazimrizvi1999@gmail.com | Phone: 224-262-0563

INSTRUCTIONS:
- Start with: "{greeting}"
- 3 short paragraphs ONLY — total under 150 words
- Paragraph 1: One sentence — why you're reaching out and the specific role
- Paragraph 2: One or two sentences — your most relevant achievement for THIS role specifically
- Paragraph 3: Ask for a quick 15-minute call. Mention resume is attached.
- Sign off: "Best,\\nKazim Raza\\n224-262-0563 | kazimrizvi1999@gmail.com"
- Tone: Confident, direct, human — NOT corporate or robotic
- Do NOT use bullet points
- Do NOT use phrases like "I hope this email finds you well"

Also write a subject line. Format your response EXACTLY as:
SUBJECT: <subject line here>
BODY:
<email body here>"""

    response = generate(prompt, max_tokens=400)

    # Parse subject and body
    subject = f"RE: {job.title} Role — Kazim Raza (OPT, Available Now)"
    body = response

    if "SUBJECT:" in response:
        lines = response.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("SUBJECT:"):
                subject = line.replace("SUBJECT:", "").strip()
            if line.strip() == "BODY:":
                body = "\n".join(lines[i+1:]).strip()
                break

    return subject, body


# ── Email sender ──────────────────────────────────────────────────────────────

def _send_email(to_email: str, subject: str, body: str, resume_pdf_path: str = None) -> bool:
    """Send email via Gmail SMTP with optional resume attachment."""
    if not config.EMAIL_SENDER or not config.EMAIL_PASSWORD:
        logger.error("EMAIL_SENDER and EMAIL_PASSWORD not set in .env")
        return False

    try:
        msg = MIMEMultipart()
        msg["From"] = config.EMAIL_SENDER
        msg["To"] = to_email
        msg["Subject"] = subject

        msg.attach(MIMEText(body, "plain"))

        # Attach resume PDF if available
        if resume_pdf_path and Path(resume_pdf_path).exists():
            with open(resume_pdf_path, "rb") as f:
                attachment = MIMEApplication(f.read(), _subtype="pdf")
                attachment.add_header(
                    "Content-Disposition",
                    "attachment",
                    filename="Kazim_Raza_Resume.pdf"
                )
                msg.attach(attachment)
            logger.info("Resume attached: %s", resume_pdf_path)

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.EMAIL_SENDER, config.EMAIL_PASSWORD)
            server.send_message(msg)

        logger.info("Email sent to %s | Subject: %s", to_email, subject)
        return True

    except Exception as e:
        logger.error("Failed to send email to %s: %s", to_email, e)
        return False


# ── Main entry point ──────────────────────────────────────────────────────────

def send_outreach_email(job: Job) -> dict:
    """
    Full pipeline for one job:
    1. Find company domain
    2. Scrape LinkedIn for HR/Manager name
    3. Generate email patterns + verify
    4. Write AI cold email
    5. Send with resume attached
    6. Log to database

    Returns dict with results.
    """
    session = get_session()
    result = {
        "job_id": job.job_id,
        "company": job.company,
        "email_found": "",
        "sent": False,
        "error": "",
    }

    try:
        # Step 1: Get domain
        domain = _extract_domain(job)
        if not domain:
            result["error"] = "Could not determine company domain"
            logger.warning("No domain for %s", job.company)
            return result

        logger.info("Company domain: %s", domain)

        # Step 2: Find HR/Manager on LinkedIn
        first_name, last_name = _find_contact_on_linkedin(job.company, job.title)
        contact_display = f"{first_name.capitalize()} {last_name.capitalize()}".strip() if first_name else ""

        # Step 3: Generate email patterns and find valid one
        patterns = _generate_email_patterns(first_name, last_name, domain)
        target_email = _find_valid_email(patterns)

        if not target_email:
            result["error"] = "No valid email found"
            logger.warning("No email found for %s @ %s", job.company, domain)
            return result

        result["email_found"] = target_email
        logger.info("Target email: %s", target_email)

        # Step 4: Write AI cold email
        subject, body = _write_cold_email(job, first_name)

        # Step 5: Send with resume attached
        resume_path = job.tailored_resume_pdf or ""
        sent = _send_email(target_email, subject, body, resume_path)
        result["sent"] = sent

        # Step 6: Log to database
        db_job = session.get(Job, job.job_id)
        if db_job:
            event_detail = (
                f"Cold email {'sent' if sent else 'FAILED'} to {target_email} | "
                f"Contact: {contact_display or 'Unknown'} | "
                f"Subject: {subject}"
            )
            session.add(ApplicationLog(
                job_id=job.job_id,
                event="email_outreach",
                detail=event_detail
            ))
            if sent:
                db_job.application_notes = (
                    (db_job.application_notes or "") +
                    f"\nCold email sent to {target_email} on {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}"
                )
            session.commit()

    except Exception as e:
        result["error"] = str(e)
        logger.error("Email outreach failed for %s: %s", job.company, e)
        session.add(ApplicationLog(
            job_id=job.job_id,
            event="error",
            detail=f"Email outreach error: {e}"
        ))
        session.commit()
    finally:
        session.close()

    return result


def run_outreach_for_qualified_jobs(limit: int = 20) -> list[dict]:
    """
    Run email outreach for all qualified jobs that haven't been emailed yet.
    Sends max `limit` emails per run to avoid Gmail spam filters.
    """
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

    logger.info("Running email outreach for %d qualified jobs", len(jobs))
    results = []
    for i, job in enumerate(jobs):
        logger.info("[%d/%d] Outreach: %s @ %s", i+1, len(jobs), job.title, job.company)
        result = send_outreach_email(job)
        results.append(result)

        if result["sent"]:
            logger.info("Sent to %s", result["email_found"])
        else:
            logger.warning("Not sent: %s", result["error"])

        # Rate limiting — max 20 emails/day, space them out
        time.sleep(3)

    sent_count = sum(1 for r in results if r["sent"])
    logger.info("Outreach complete: %d/%d emails sent", sent_count, len(jobs))
    return results
