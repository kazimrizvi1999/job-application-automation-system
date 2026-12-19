"""
Email Outreach Module — improved waterfall email finder
Waterfall order:
  1. Hunter.io domain search       (25/month free)
  2. Hunter.io email finder        (same quota)
  3. Prospeo.io                    (75/month free)
  4. Snov.io                       (50/month free)
  5. Common HR patterns + SMTP verification (FREE, no quota)
  6. Website scraping              (unlimited)

Manual fallback: UI lets user type any email and still send.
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
    "lever.co", "workday.com", "myworkdayjobs.com", "icims.com", "taleo.net",
    "ziprecruiter.com", "dice.com", "careerbuilder.com", "wellfound.com",
    "builtin.com", "otta.com", "workatastartup.com", "smartrecruiters.com",
    "ashbyhq.com", "rippling.com", "breezy.hr", "jobvite.com",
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
    "bosch": "bosch.com", "cisco": "cisco.com", "dell": "dell.com",
    "hp": "hp.com", "qualcomm": "qualcomm.com", "amd": "amd.com",
    "sap": "sap.com", "servicenow": "servicenow.com", "hubspot": "hubspot.com",
    "mongodb": "mongodb.com", "databricks": "databricks.com",
    "openai": "openai.com", "anthropic": "anthropic.com",
    "stefanini": "stefanini.com", "okta": "okta.com", "twilio": "twilio.com",
    "figma": "figma.com", "notion": "notion.so", "linear": "linear.app",
    "vercel": "vercel.com", "netlify": "netlify.com", "cloudflare": "cloudflare.com",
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

# Common HR/recruiting email prefixes to try when guessing
HR_EMAIL_PREFIXES = [
    "hr", "recruiting", "talent", "careers", "hiring",
    "jobs", "recruit", "people", "humanresources",
    "talentacquisition", "hr.manager", "recruiting.team",
]


# ── Domain extraction ─────────────────────────────────────────────────────────

def _extract_domain(job: Job) -> str:
    """Get company domain — tries URL, description text, known list, then guesses."""

    # 1. Try to extract from job URL (skip if it's a job board)
    try:
        parsed = urlparse(job.url)
        host = parsed.netloc.lower().replace("www.", "")
        if host and not any(b in host for b in JOB_BOARDS):
            return host
    except Exception:
        pass

    # 2. Scan job description for a company website mention
    if job.description:
        # Look for explicit website patterns like "visit example.com" or "at example.com"
        website_patterns = [
            r'(?:website|visit|www)\s*[:\-]?\s*([\w\-]+\.(?:com|io|ai|co|net|org))',
            r'([\w\-]+\.(?:com|io|ai|co|net|org))/(?:careers|jobs|about)',
        ]
        for pat in website_patterns:
            m = re.search(pat, job.description, re.IGNORECASE)
            if m:
                domain = m.group(1).lower().replace("www.", "")
                if not any(b in domain for b in JOB_BOARDS) and _domain_exists(domain):
                    return domain

    company = job.company.strip()

    # 3. Known domain map
    first_word = re.sub(r"[^a-z]", "", company.lower().split()[0]) if company else ""
    if first_word in KNOWN_DOMAINS:
        return KNOWN_DOMAINS[first_word]

    # Check full company key against known domains
    full_key = re.sub(r"[^a-z]", "", company.lower())
    if full_key in KNOWN_DOMAINS:
        return KNOWN_DOMAINS[full_key]

    # 4. Guess domain from company name
    words = re.sub(r"[^a-z0-9 ]", "", company.lower()).split()
    meaningful = [w for w in words if w not in NOISE_WORDS and len(w) > 1]
    if not meaningful:
        return ""

    candidates = []
    # Try single first word
    candidates.append(f"{meaningful[0]}.com")
    # Try first two words joined
    if len(meaningful) >= 2:
        candidates.append(f"{''.join(meaningful[:2])}.com")
        candidates.append(f"{meaningful[0]}-{meaningful[1]}.com")
    # Try all words joined
    if len(meaningful) >= 3:
        candidates.append(f"{''.join(meaningful)}.com")
    # Try with .io and .ai for tech companies
    candidates.append(f"{meaningful[0]}.io")
    candidates.append(f"{meaningful[0]}.ai")

    for domain in candidates:
        if _domain_exists(domain):
            return domain

    return candidates[0] if candidates else ""


def _domain_exists(domain: str) -> bool:
    try:
        import socket
        socket.setdefaulttimeout(1)
        socket.gethostbyname(domain)
        return True
    except Exception:
        return False


# ── Method 1: Hunter.io domain search ────────────────────────────────────────

def _hunter_find_email(domain: str, company: str, api_key: str = "") -> list[dict]:
    api_key = api_key or getattr(config, "HUNTER_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        return []
    try:
        resp = requests.get(
            "https://api.hunter.io/v2/domain-search",
            params={"domain": domain, "api_key": api_key, "limit": 10, "type": "personal"},
            timeout=10,
        )
        data = resp.json()
        if resp.status_code != 200:
            logger.warning("Hunter.io error: %s", data.get("errors", resp.status_code))
            return []
        results = []
        for e in data.get("data", {}).get("emails", []):
            email = e.get("value", "")
            confidence = e.get("confidence", 0)
            if email and confidence >= 70:  # 50-69 = unverified guesses
                results.append({
                    "email": email.lower(),
                    "confidence": confidence,
                    "name": f"{e.get('first_name','')} {e.get('last_name','')}".strip(),
                    "position": e.get("position", ""),
                    "source": "hunter.io",
                })
        logger.info("Hunter.io found %d emails for %s", len(results), domain)
        return results
    except Exception as e:
        logger.warning("Hunter.io failed: %s", e)
        return []


# ── Method 2: Hunter.io email finder ─────────────────────────────────────────

def _hunter_email_finder(domain: str, api_key: str = "") -> list[dict]:
    api_key = api_key or getattr(config, "HUNTER_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        return []
    # Only try 3 combinations to keep latency low
    candidates = [("recruiting", "team"), ("talent", "manager"), ("hr", "manager")]
    for first, last in candidates:
        try:
            resp = requests.get(
                "https://api.hunter.io/v2/email-finder",
                params={"domain": domain, "first_name": first,
                        "last_name": last, "api_key": api_key},
                timeout=5,
            )
            data = resp.json().get("data", {})
            email = data.get("email", "")
            score = data.get("score", 0)
            if email and score >= 70:  # below 70 = unreliable guess
                return [{
                    "email": email.lower(),
                    "confidence": score,
                    "name": f"{first.capitalize()} {last.capitalize()}",
                    "position": "HR / Recruiting",
                    "source": "hunter.io/finder",
                }]
        except Exception:
            continue
    return []


# ── Method 2c: Hunter.io email format (FREE — no quota impact) ────────────────

def _hunter_get_format(domain: str, api_key: str = "") -> str:
    """
    Returns the email pattern for a domain, e.g. '{first}.{last}'.
    This endpoint is FREE and does NOT count against the 25/month quota.
    """
    api_key = api_key or getattr(config, "HUNTER_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        return ""
    try:
        resp = requests.get(
            "https://api.hunter.io/v2/email-format",
            params={"domain": domain, "api_key": api_key},
            timeout=8,
        )
        if resp.status_code == 200:
            patterns = resp.json().get("data", {}).get("patterns", [])
            if patterns:
                # Return the most common pattern
                return sorted(patterns, key=lambda p: p.get("pattern_probability", 0), reverse=True)[0].get("pattern", "")
    except Exception:
        pass
    return ""


# ── Method 3: Prospeo.io ──────────────────────────────────────────────────────

def _prospeo_find_email(domain: str, company: str) -> list[dict]:
    api_key = getattr(config, "PROSPEO_API_KEY", "")
    if not api_key or "your_" in api_key.lower():
        return []
    try:
        resp = requests.post(
            "https://api.prospeo.io/domain-search",
            headers={"Content-Type": "application/json", "X-KEY": api_key},
            json={"company": domain, "limit": 10},
            timeout=10,
        )
        data = resp.json()
        if resp.status_code != 200:
            logger.warning("Prospeo error %d: %s", resp.status_code, data)
            return []
        results = []
        for person in data.get("response", {}).get("email_list", []):
            email = (person.get("email") or "").lower()
            if not email:
                continue
            local = email.split("@")[0]
            if any(s in local for s in SKIP_PREFIXES):
                continue
            results.append({
                "email": email,
                "confidence": 85,
                "name": f"{person.get('first_name','')} {person.get('last_name','')}".strip(),
                "position": person.get("job_title", ""),
                "source": "prospeo.io",
            })
        logger.info("Prospeo found %d emails for %s", len(results), company)
        return results
    except Exception as e:
        logger.warning("Prospeo failed: %s", e)
        return []


# ── Method 4: Snov.io (50 searches/month free) ────────────────────────────────

def _snov_find_email(domain: str) -> list[dict]:
    """
    Snov.io free tier: 50 domain searches/month.
    Add to .env: SNOV_USER_ID and SNOV_SECRET (from snov.io dashboard → API).
    """
    user_id = getattr(config, "SNOV_USER_ID", "")
    secret  = getattr(config, "SNOV_SECRET", "")
    if not user_id or not secret:
        return []
    try:
        token_resp = requests.post(
            "https://api.snov.io/v1/oauth/access_token",
            data={"grant_type": "client_credentials",
                  "client_id": user_id, "client_secret": secret},
            timeout=8,
        )
        token = token_resp.json().get("access_token", "")
        if not token:
            return []
        resp = requests.post(
            "https://api.snov.io/v1/get-emails-from-domain",
            data={"access_token": token, "domain": domain,
                  "type": "personal", "limit": 10},
            timeout=10,
        )
        results = []
        for person in resp.json().get("emails", []):
            email = (person.get("email") or "").lower()
            if not email:
                continue
            local = email.split("@")[0]
            if any(s in local for s in SKIP_PREFIXES):
                continue
            results.append({
                "email": email,
                "confidence": int(person.get("emailQuality", 70)),
                "name": f"{person.get('firstName','')} {person.get('lastName','')}".strip(),
                "position": person.get("currentTitle", ""),
                "source": "snov.io",
            })
        logger.info("Snov.io found %d emails for %s", len(results), domain)
        return results
    except Exception as e:
        logger.warning("Snov.io failed: %s", e)
        return []


# ── Method 5: SMTP email verification (FREE — no API, no quota) ──────────────

def _verify_email_hunter(email: str, api_key: str) -> bool:
    """Use Hunter.io's free email verifier to check deliverability."""
    if not api_key:
        return False  # no key → can't verify, block sending
    try:
        import requests as _req
        resp = _req.get(
            "https://api.hunter.io/v2/email-verifier",
            params={"email": email, "api_key": api_key},
            timeout=10,
        )
        if resp.status_code == 429:
            logger.warning("Hunter verifier quota exhausted — blocking send")
            return False  # quota exhausted → block sending
        if resp.status_code != 200:
            return False  # verifier unavailable → block to avoid bounces
        data = resp.json().get("data", {})
        status = data.get("status", "")
        score  = data.get("score", 0)
        logger.info("Hunter verify %s → status=%s score=%s", email, status, score)
        # Only send to explicitly deliverable emails — skip risky and undeliverable
        if status in ("undeliverable", "risky"):
            logger.warning("Hunter verifier: %s is %s — skipping", email, status)
            return False
        if status == "deliverable":
            return True
        # Unknown status — only send if confidence score is high enough
        return int(score) >= 70
    except Exception:
        return False  # network error → block to avoid bounces


def _verify_email_smtp(email: str) -> bool:
    """
    Verify an email address by connecting to the company's mail server
    and doing an RCPT TO check — without actually sending anything.
    Completely free. Works for most domains. May fail if:
      - Port 25 is blocked by your ISP (common on home networks)
      - The domain uses a catch-all mailbox (always returns 250)
    """
    domain = email.split("@")[1]
    try:
        import dns.resolver as _resolver
        records = _resolver.resolve(domain, "MX")
        mx = str(sorted(records, key=lambda r: r.preference)[0].exchange).rstrip(".")
        with smtplib.SMTP(timeout=4) as smtp:
            smtp.connect(mx, 25)
            smtp.helo("verify.local")
            smtp.mail("verify@verify.local")
            code, _ = smtp.rcpt(email)
            smtp.quit()
            return code == 250
    except Exception:
        return False


def _smtp_verify_hr_patterns(domain: str, format_pattern: str = "") -> list[dict]:
    """
    Generate common HR email patterns for the domain and verify each via SMTP.
    If Hunter gave us the email format, use that to generate smarter guesses.
    Returns verified emails only.
    """
    candidates = []

    # Pattern-based guesses if Hunter told us the format
    if format_pattern:
        for first, last in [("hr", "manager"), ("talent", "acquisition"),
                             ("recruiting", "team"), ("people", "operations")]:
            guessed = format_pattern.replace("{first}", first).replace("{last}", last)
            guessed = re.sub(r"[^a-z0-9.\-_]", "", guessed.lower())
            candidates.insert(0, f"{guessed}@{domain}")

    # Try top 4 generic HR prefixes only (SMTP verify is slow — keep total attempts low)
    for prefix in HR_EMAIL_PREFIXES[:4]:
        candidates.append(f"{prefix}@{domain}")

    seen = set()
    verified = []
    for email in candidates:
        if email in seen:
            continue
        seen.add(email)
        logger.info("SMTP verify: %s", email)
        if _verify_email_smtp(email):
            local = email.split("@")[0]
            verified.append({
                "email": email,
                "confidence": 75,
                "name": "",
                "position": local.replace(".", " ").replace("-", " ").title(),
                "source": "smtp_verified",
            })
            break  # one verified address is enough

    return verified


# ── Method 6: Website scraping ────────────────────────────────────────────────

def _scrape_website_emails(domain: str) -> list[dict]:
    pages = [
        f"https://{domain}/contact",
        f"https://{domain}/careers",
        f"https://www.{domain}/contact",
    ]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    found = []
    for page in pages:
        try:
            resp = requests.get(page, headers=headers, timeout=5)
            if resp.status_code != 200:
                continue
            # Find emails matching domain AND mailto: links
            emails_found = set(EMAIL_REGEX.findall(resp.text))
            mailto_emails = set(re.findall(r'mailto:([^\s"\'<>]+)', resp.text, re.IGNORECASE))
            all_emails = emails_found | mailto_emails
            for e in all_emails:
                e = e.lower().strip(".,;")
                if not re.match(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", e):
                    continue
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
            time.sleep(0.3)
        except Exception:
            continue
    return found


# ── Rank and pick best email ──────────────────────────────────────────────────

def _pick_best_email(candidates: list[dict]) -> dict:
    if not candidates:
        return {}

    # Deduplicate by email address
    seen = set()
    unique = []
    for c in candidates:
        if c["email"] not in seen:
            seen.add(c["email"])
            unique.append(c)

    def score(c):
        pos   = (c.get("position") or "").lower()
        local = c["email"].split("@")[0].lower()
        hr_score = sum(1 for kw in HR_KEYWORDS if kw in pos or kw in local)
        # Prefer API-verified sources over website scraping
        source_bonus = {"hunter.io": 30, "hunter.io/finder": 25, "prospeo.io": 25,
                        "snov.io": 20, "smtp_verified": 20, "website": 5}.get(c.get("source",""), 0)
        return (hr_score * 100) + source_bonus + c.get("confidence", 0)

    return max(unique, key=score)


# ── Main waterfall ────────────────────────────────────────────────────────────

def find_real_email(job: Job, user_keys: dict | None = None) -> tuple[str, str, str]:
    """
    Find a real verified email for this job's company.
    Returns (email, name, source) or ("", "", "not_found").
    """
    hunter_key = (user_keys or {}).get("hunter_api_key") or getattr(config, "HUNTER_API_KEY", "")

    domain = _extract_domain(job)
    if not domain:
        logger.warning("Could not determine domain for %s", job.company)
        return "", "", "no_domain"

    logger.info("Finding email for %s (domain: %s)", job.company, domain)
    all_candidates = []

    # 1. Hunter.io domain search
    results = _hunter_find_email(domain, job.company, api_key=hunter_key)
    all_candidates.extend(results)
    if all_candidates:
        logger.info("Found via Hunter.io domain search")

    # 2. Hunter.io email finder
    if not all_candidates:
        results = _hunter_email_finder(domain, api_key=hunter_key)
        all_candidates.extend(results)

    # 3. Prospeo.io
    if not all_candidates:
        results = _prospeo_find_email(domain, job.company)
        all_candidates.extend(results)

    # 4. Snov.io
    if not all_candidates:
        results = _snov_find_email(domain)
        all_candidates.extend(results)

    # 6. Website scraping (last resort — 3 pages, 5s timeout each)
    if not all_candidates:
        logger.info("Scraping website for emails")
        results = _scrape_website_emails(domain)
        all_candidates.extend(results)

    if not all_candidates:
        logger.warning("No email found for %s (%s)", job.company, domain)
        return "", "", "not_found"

    # Sort all candidates by confidence descending, verify each in order
    ranked = sorted(all_candidates, key=lambda c: c.get("confidence", 0), reverse=True)
    for candidate in ranked:
        logger.info("Verifying %s (%s) via %s",
                    candidate["email"], candidate.get("position", "—"), candidate.get("source"))
        if _verify_email_hunter(candidate["email"], hunter_key):
            return candidate["email"], candidate.get("name", ""), candidate.get("source", "")
        logger.warning("Skipping %s — failed verification", candidate["email"])

    logger.warning("All found emails failed verification for %s", job.company)
    return "", "", "undeliverable"


# ── AI email writer ───────────────────────────────────────────────────────────

def _pick_relevant_achievements(master: dict, jd_text: str) -> str:
    """Return the 2-3 most JD-relevant achievements from master resume as bullet lines."""
    jd_lower = jd_text.lower()

    scored = []
    for proj in master.get("projects", []):
        tech_str = " ".join(proj.get("tech", [])).lower()
        name_str = proj.get("name", "").lower()
        first_bullet = proj["bullets"][0] if proj.get("bullets") else ""
        combined = f"{name_str} {tech_str} {first_bullet.lower()}"
        score = sum(1 for word in combined.split() if len(word) > 3 and word in jd_lower)
        scored.append((score, f"- {proj['name']}: {first_bullet}"))

    for exp in master.get("experience", []):
        first_bullet = exp["bullets"][0] if exp.get("bullets") else ""
        combined = f"{exp.get('title','').lower()} {exp.get('company','').lower()} {first_bullet.lower()}"
        score = sum(1 for word in combined.split() if len(word) > 3 and word in jd_lower)
        scored.append((score, f"- {exp['title']} @ {exp['company']}: {first_bullet}"))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = [line for _, line in scored[:3]]
    return "\n".join(top)


def _write_cold_email(job: Job, contact_name: str, user_keys: dict | None = None) -> tuple[str, str]:
    """Write a JD-tailored cold email from resume master facts."""
    import json
    master = {}
    # Load from DB first (non-admin users), fall back to local file (admin)
    try:
        from database.db import get_session
        from database.models import UserSettings
        s = get_session()
        row = s.get(UserSettings, job.user_id) if job.user_id else None
        s.close()
        if row and row.resume_master:
            master = json.loads(row.resume_master)
    except Exception:
        pass
    if not master:
        if job.user_id:
            raise ValueError("No resume on file. Please upload your resume in Settings before sending cold emails.")
        try:
            master = json.loads(Path(config.RESUME_MASTER_PATH).read_text(encoding="utf-8"))
        except Exception:
            pass

    try:
        contact    = master.get("contact", {})
        name       = master.get("name") or contact.get("name", "Candidate")
        email_addr = contact.get("email", "")
        phone      = contact.get("phone", "")
        linkedin   = contact.get("linkedin", "")
        visa       = master.get("visa_status_line") or master.get("work_authorization", "")
        summary    = master.get("cold_email_summary", "")
    except Exception:
        name = email_addr = phone = linkedin = visa = summary = ""
    name = name or "Candidate"

    greeting   = f"Hi {contact_name.split()[0].capitalize()}," if contact_name else "Hi,"
    jd_snippet = (job.description or "")[:1800]
    achievements = _pick_relevant_achievements(master, jd_snippet)

    signoff_parts = [name]
    if phone:      signoff_parts.append(phone)
    if email_addr: signoff_parts.append(email_addr)
    if linkedin:   signoff_parts.append(linkedin)
    signoff = "Best,\n\n" + signoff_parts[0] + "\n" + " | ".join(signoff_parts[1:])

    prompt = f"""Write a cold outreach email from {name} to a recruiter at {job.company}. It must read like a real person wrote it — direct, confident, zero corporate filler.

ROLE: {job.title} at {job.company}

JOB DESCRIPTION:
{jd_snippet}

CANDIDATE PROFILE:
{summary}

MOST RELEVANT ACHIEVEMENT (use the single best one):
{achievements}

STRUCTURE — follow this exactly:
1. First line is exactly: "{greeting}"
2. Para 1 (1-2 sentences): One specific thing from the job description that genuinely caught your attention — a technical problem, a stack choice, a scale challenge. NOT generic praise. NOT "I came across your posting." Something a real engineer would notice.
3. Para 2 (2-3 sentences): Lead with the achievement above using real numbers. Connect it to what the role needs — but do NOT copy JD phrases word-for-word.
4. Para 3 (1-2 sentences): Confident, direct ask for a short call. Something like "Would you be open to a quick 15-minute call this week?" No hedging, no "I hope to hear from you."
5. Close with exactly:
{signoff}

HARD RULES:
- 120-160 words total. One blank line between paragraphs.
- Never fabricate facts. Every number, metric or tool must appear in CANDIDATE PROFILE or MOST RELEVANT ACHIEVEMENT above — nothing invented.
- Do NOT mention visa status, work authorization, OPT, CPT, F-1, sponsorship, or immigration in any form.
- Plain text only — no markdown, no asterisks, no hashtags.

BANNED PHRASES (automatic fail):
"excited/thrilled/passionate" · "innovative/pioneering" · "aligns with my goals" · "I believe I would be a great fit" · "unique opportunity" · "look forward to hearing from you" · any sentence that sounds like a cover letter opener.

SUBJECT: <6-9 words, specific to this role and company>
BODY:
<email body starting with "{greeting}">"""

    # Headroom: reasoning models (gpt-oss) spend part of the budget thinking first.
    response = generate(prompt, max_tokens=2000, user_keys=user_keys)

    subject = f"{job.title} — {name}"

    # Models sometimes add markdown ("**Subject:**", "**BODY:**"); strip ** before parsing.
    lines = [l.replace("**", "") for l in response.split("\n")]
    body    = "\n".join(lines).strip()

    def _is(line: str, label: str) -> bool:
        return line.strip().lower().startswith(label)

    subject_found = False
    body_start_idx = None

    for i, line in enumerate(lines):
        if _is(line, "subject:") and not subject_found:
            subject = line.strip()[len("subject:"):].strip()
            subject_found = True
            continue
        if line.strip().lower() == "body:":
            body_start_idx = i + 1
            break
        # No explicit BODY: marker — body starts after the SUBJECT line
        if subject_found and body_start_idx is None and line.strip():
            body_start_idx = i
            break

    if body_start_idx is not None:
        body_lines = [
            l for l in lines[body_start_idx:]
            if not _is(l, "subject:")   # strip any stray SUBJECT lines
        ]
        body = "\n".join(body_lines).strip()

    return subject, body


# ── Email sender ──────────────────────────────────────────────────────────────

def _send_email(
    to_email: str,
    subject: str,
    body: str,
    resume_pdf_path: str = "",
    user_keys: dict | None = None,
) -> bool:
    """Send a cold email. Uses user_keys if provided, falls back to global .env creds."""
    sender   = (user_keys or {}).get("email_sender")   or config.EMAIL_SENDER
    password = (user_keys or {}).get("email_password")  or config.EMAIL_PASSWORD
    host     = (user_keys or {}).get("smtp_host")       or config.SMTP_HOST
    port     = (user_keys or {}).get("smtp_port")       or config.SMTP_PORT

    if not sender or not password:
        logger.error("Email credentials not configured — set email_sender/email_password in Settings")
        return False
    try:
        msg = MIMEMultipart()
        msg["From"]    = sender
        msg["To"]      = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))

        if resume_pdf_path and Path(resume_pdf_path).exists():
            with open(resume_pdf_path, "rb") as f:
                att = MIMEApplication(f.read(), _subtype="pdf")
                filename = Path(resume_pdf_path).name
                att.add_header("Content-Disposition", "attachment", filename=filename)
                msg.attach(att)

        with smtplib.SMTP(host, port) as server:
            server.ehlo()
            server.starttls()
            server.login(sender, password)
            server.send_message(msg)

        logger.info("Email sent to %s", to_email)
        return True
    except Exception as e:
        logger.error("Send failed to %s: %s", to_email, e)
        return False


# ── Preview + Send ────────────────────────────────────────────────────────────

def get_email_preview(job: Job, user_keys: dict | None = None) -> dict:
    """Find real email + generate preview. Always returns preview — email may be empty."""
    email, name, method = find_real_email(job, user_keys=user_keys)

    if not email:
        hunter_set = bool((user_keys or {}).get("hunter_api_key") or getattr(config, "HUNTER_API_KEY", ""))
        apis_set = hunter_set or any([
            bool(getattr(config, "PROSPEO_API_KEY", "")),
            bool(getattr(config, "SNOV_USER_ID", "")),
        ])
        hint = "" if apis_set else " Tip: add HUNTER_API_KEY / PROSPEO_API_KEY / SNOV_USER_ID to .env for better results."
        return {
            "error": f"No email found automatically for {job.company}.{hint} Enter one manually."
        }

    subject, body = _write_cold_email(job, name, user_keys=user_keys)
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
        .order_by(Job.match_score.desc())
        .limit(limit).all()
    )
    session.close()
    results = []
    for i, job in enumerate(jobs):
        logger.info("[%d/%d] %s @ %s", i + 1, len(jobs), job.title, job.company)
        results.append(send_outreach_email(job))
        time.sleep(2)
    return results
