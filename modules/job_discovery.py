"""
Job Discovery Module
Sources: LinkedIn (guest API, free), Indeed (RSS), Remotive, Jobicy, Simplify, JSearch (optional RapidAPI)
"""

import hashlib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote_plus

import requests

import config
from database.db import get_session
from database.models import Job, ApplicationLog, RawJob, ScrapeCache

logger = logging.getLogger(__name__)

_GERMAN_PATTERN = re.compile(r"\(m/w/d\)|\(w/m/d\)|\(f/m/d\)|\(mwd\)", re.IGNORECASE)


# ── helpers ───────────────────────────────────────────────────────────────────

POOL_MAX_AGE_HOURS = 48


def _source_hash(url: str, title: str, company: str) -> str:
    """Global dedup key for the raw_jobs pool."""
    return hashlib.md5(f"{url}{title}{company}".encode()).hexdigest()[:16]


def _user_job_id(user_id: str, url: str, title: str, company: str) -> str:
    """Per-user job pk — same source listing gets a unique row per user."""
    return hashlib.md5(f"{user_id}{url}{title}{company}".encode()).hexdigest()[:16]


def _is_non_us(title: str, location: str) -> bool:
    if _GERMAN_PATTERN.search(title):
        return True
    non_us = [
        "germany", "deutschland", "berlin", "munich", "münchen", "hamburg",
        "köln", "frankfurt", "austria", "switzerland", "netherlands", "london",
        "paris", "remote - europe", "europe only", "uk", "canada only",
        "australia", "india", "singapore", "toronto", "vancouver",
    ]
    loc_lower = location.lower()
    return any(s in loc_lower for s in non_us)


def _opt_flag(description: str, title: str) -> tuple[bool, str]:
    combined = (description + " " + title).lower()
    # Positive signals win first
    for pos in config.OPT_POSITIVE_SIGNALS:
        if pos in combined:
            return True, f"OPT friendly: '{pos}'"
    for neg in config.OPT_NEGATIVE_SIGNALS:
        if neg in combined:
            return False, f"OPT blocker: '{neg}'"
    # No mention either way — do not assume compatible
    return True, "no_mention"


def _is_fresh(session, cache_key: str) -> bool:
    """Return True if this source/keyword was scraped within POOL_MAX_AGE_HOURS."""
    row = session.query(ScrapeCache).filter_by(cache_key=cache_key).first()
    if not row:
        return False
    age = datetime.utcnow() - row.last_scraped.replace(tzinfo=None)
    return age.total_seconds() < POOL_MAX_AGE_HOURS * 3600


def _mark_scraped(session, cache_key: str, count: int) -> None:
    row = session.query(ScrapeCache).filter_by(cache_key=cache_key).first()
    if row:
        row.last_scraped = datetime.utcnow()
        row.job_count = count
    else:
        session.add(ScrapeCache(
            cache_key=cache_key,
            last_scraped=datetime.utcnow(),
            job_count=count,
        ))
    session.commit()


def _save_to_pool(session, raw: dict) -> bool:
    """
    Upsert one raw listing into the global pool.
    - New listing: insert and return True.
    - Existing listing: refresh scraped_at so it stays in the 48h pool window, return False.
    """
    url     = raw.get("url", "")
    title   = raw.get("title", "")
    company = raw.get("company", "")
    if not url or not title:
        return False
    if _is_non_us(title, raw.get("location", "")):
        return False
    # Reject listings with a known date older than 3 days (None = unknown date, let through)
    date_posted = raw.get("date_posted")
    if date_posted:
        if date_posted.tzinfo is None:
            date_posted = date_posted.replace(tzinfo=timezone.utc)
        if date_posted < datetime.now(timezone.utc) - timedelta(days=3):
            return False

    sh = _source_hash(url, title, company)
    # Check by hash first, then fall back to URL to catch cross-source dupes
    existing = (
        session.query(RawJob).filter_by(source_hash=sh).first() or
        session.query(RawJob).filter_by(url=url).first()
    )
    if existing:
        existing.scraped_at = datetime.utcnow()
        session.commit()
        return False

    session.add(RawJob(
        source_hash=sh,
        url=url,
        title=title,
        company=company,
        location=raw.get("location", ""),
        description=raw.get("description", ""),
        date_posted=raw.get("date_posted"),
        source=raw.get("source", "unknown"),
        easy_apply=bool(raw["easy_apply"]) if raw.get("easy_apply") is not None else None,
        scraped_at=datetime.utcnow(),
    ))
    session.commit()
    return True


def _get_pool_jobs(session) -> list:
    """Return all raw_jobs scraped within POOL_MAX_AGE_HOURS."""
    cutoff = datetime.utcnow() - timedelta(hours=POOL_MAX_AGE_HOURS)
    return session.query(RawJob).filter(RawJob.scraped_at >= cutoff).all()


def _assign_to_user(session, pool_jobs: list, user_id: str) -> list[str]:
    """
    Copy pool listings into the user's jobs table with per-user scoring.
    Uses a single bulk URL lookup to skip what the user already has.
    Returns list of newly added (or re-queued) job_ids.
    """
    # One query — get every URL this user already has
    existing_urls: set[str] = {
        row[0] for row in
        session.query(Job.url).filter(Job.user_id == user_id).all()
    }
    logger.info("User already has %d job URLs — pool has %d listings",
                len(existing_urls), len(pool_jobs))

    # Re-queue any existing unscored jobs so check_eligibility picks them up
    requeue_ids: list[str] = []
    if existing_urls:
        unscored = session.query(Job).filter(
            Job.user_id == user_id,
            Job.status == "pending",
            Job.match_score == 0.0,
        ).all()
        for j in unscored:
            requeue_ids.append(j.job_id)
        if requeue_ids:
            logger.info("Re-queuing %d existing unscored jobs for eligibility check", len(requeue_ids))

    new_ids: list[str] = list(requeue_ids)
    inserted = 0

    for rj in pool_jobs:
        if rj.url in existing_urls:
            continue

        job_id = _user_job_id(user_id, rj.url, rj.title, rj.company)
        easy_apply_val = bool(rj.easy_apply) if rj.easy_apply is not None else None

        session.add(Job(
            job_id=job_id,
            user_id=user_id,
            title=rj.title,
            company=rj.company,
            location=rj.location or "",
            url=rj.url,
            description=rj.description or "",
            date_posted=rj.date_posted,
            source=rj.source,
            status="pending",
            easy_apply=easy_apply_val,
        ))
        session.add(ApplicationLog(
            job_id=job_id,
            user_id=user_id,
            event="found",
            detail=f"Source: {rj.source}.",
        ))
        existing_urls.add(rj.url)  # prevent dupes within this batch
        new_ids.append(job_id)
        inserted += 1

        # Batch commit every 200 rows to avoid huge transactions
        if inserted % 200 == 0:
            session.commit()
            logger.info("  ... inserted %d so far", inserted)

    session.commit()
    logger.info("Inserted %d new jobs + %d re-queued = %d total for scoring",
                inserted, len(requeue_ids), len(new_ids))
    return new_ids


# ── Source: LinkedIn (public guest API — no auth, no Apify) ───────────────────

def _fetch_linkedin(keyword: str, max_results: int = 50) -> list[dict]:
    """
    Scrape LinkedIn's public guest jobs endpoint. No login, no Apify needed.
    Returns at most max_results listings.
    """
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        logger.warning("beautifulsoup4 not installed — skipping LinkedIn scrape")
        return []

    is_intern = any(w in keyword.lower() for w in ["intern", "internship"])
    job_type  = "I" if is_intern else "F,P"
    results: list[dict] = []
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    for start in range(0, max_results, 25):
        try:
            url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?"
                f"keywords={quote_plus(keyword)}"
                "&location=United%20States"
                "&geoId=103644278"
                f"&f_JT={job_type}"
                "&f_TPR=r604800"   # past week
                f"&start={start}"
            )
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code in (429, 403, 400):
                logger.info("LinkedIn guest API returned %d for '%s' — stopping", resp.status_code, keyword)
                break
            if resp.status_code != 200:
                break

            soup = BeautifulSoup(resp.text, "lxml")
            cards = soup.find_all("li")
            if not cards:
                break

            for card in cards:
                try:
                    # Try structured class names first, then fall back to any text/link in card
                    title_el = (
                        card.find(class_="base-search-card__title") or
                        card.find("h3") or
                        card.find("h2")
                    )
                    company_el = (
                        card.find(class_="base-search-card__subtitle") or
                        card.find("h4") or
                        card.find(class_=lambda c: c and "company" in c.lower())
                    )
                    loc_el = (
                        card.find(class_="job-search-card__location") or
                        card.find(class_=lambda c: c and "location" in c.lower())
                    )
                    # Prefer the full-link anchor, otherwise any /jobs/view/ href
                    link_el = card.find("a", class_="base-card__full-link", href=True)
                    if not link_el:
                        link_el = card.find("a", href=lambda h: h and "/jobs/view/" in h)
                    if not link_el:
                        link_el = card.find("a", href=True)

                    title    = title_el.get_text(strip=True)   if title_el   else ""
                    company  = company_el.get_text(strip=True) if company_el else ""
                    location = loc_el.get_text(strip=True)     if loc_el     else "United States"
                    href     = link_el["href"]                  if link_el    else ""

                    if href and "?" in href:
                        href = href.split("?")[0]

                    if not title or not href:
                        continue

                    results.append({
                        "title": title,
                        "company": company,
                        "location": location,
                        "url": href,
                        "description": f"{title} at {company}. Location: {location}.",
                        "date_posted": None,
                        "source": "linkedin",
                        "easy_apply": True,
                    })
                except Exception:
                    continue

            time.sleep(1.5)  # polite delay between pages
        except Exception as e:
            logger.warning("LinkedIn guest scrape failed for '%s' at start=%d: %s", keyword, start, e)
            break

    logger.info("LinkedIn guest: %d listings for '%s'", len(results), keyword)
    return results


# ── Source: Indeed (RSS feed — reliable, no JS needed) ────────────────────────

def _fetch_indeed(keyword: str) -> list[dict]:
    """Fetch Indeed jobs via their public RSS feed."""
    results = []
    try:
        import xml.etree.ElementTree as ET

        rss_url = (
            "https://www.indeed.com/rss?"
            f"q={quote_plus(keyword + ' OPT sponsorship')}"
            "&l=United+States"
            "&fromage=3"
            "&sort=date"
            "&limit=50"
        )
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/rss+xml, application/xml, text/xml",
        }
        resp = requests.get(rss_url, headers=headers, timeout=20)
        if resp.status_code in (403, 429):
            return []   # Indeed is blocking — skip silently
        if resp.status_code != 200:
            logger.warning("Indeed RSS returned %d for '%s'", resp.status_code, keyword)
            return []

        root = ET.fromstring(resp.content)
        items = root.findall(".//item")

        for item in items:
            title = (item.findtext("title") or "").strip()
            url = (item.findtext("link") or "").strip()
            company_loc = (item.findtext("source") or "").strip()
            description = (item.findtext("description") or "").strip()
            pub_date_str = (item.findtext("pubDate") or "").strip()

            # Parse location from title (Indeed format: "Job Title - Company - City, ST")
            company = ""
            location = ""
            if " - " in title:
                parts = title.split(" - ")
                if len(parts) >= 3:
                    title = parts[0].strip()
                    company = parts[1].strip()
                    location = parts[2].strip()
                elif len(parts) == 2:
                    title = parts[0].strip()
                    company = parts[1].strip()

            posted = None
            if pub_date_str:
                try:
                    from email.utils import parsedate_to_datetime
                    posted = parsedate_to_datetime(pub_date_str)
                except Exception:
                    pass

            if title and url:
                results.append({
                    "title": title,
                    "company": company or company_loc,
                    "location": location or "United States",
                    "url": url,
                    "description": re.sub(r"<[^>]+>", " ", description),  # strip HTML tags
                    "date_posted": posted,
                    "source": "indeed",
                })

    except Exception as e:
        logger.warning("Indeed RSS failed for '%s': %s", keyword, e)

    logger.info("Indeed:   %d listings for '%s'", len(results), keyword)
    return results


# ── Source: Remotive (free, US/global remote tech jobs) ──────────────────────

def _fetch_remotive(keyword: str) -> list[dict]:
    results = []
    try:
        url = "https://remotive.com/api/remote-jobs"
        params = {"search": keyword, "limit": 50}
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        cutoff = datetime.now(timezone.utc) - timedelta(days=config.SEARCH_RADIUS_DAYS)
        for item in resp.json().get("jobs", []):
            pub = item.get("publication_date", "")
            posted = None
            if pub:
                try:
                    posted = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                    if posted.tzinfo is None:
                        posted = posted.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
            if posted and posted < cutoff:
                continue
            results.append({
                "title": item.get("title", ""),
                "company": item.get("company_name", ""),
                "location": item.get("candidate_required_location", "Remote"),
                "url": item.get("url", ""),
                "description": re.sub(r"<[^>]+>", " ", item.get("description", "")),
                "date_posted": posted,
                "source": "remotive",
            })
    except Exception as e:
        logger.warning("Remotive fetch failed for '%s': %s", keyword, e)
    return results


# ── Source: Jobicy (free, US remote jobs) ─────────────────────────────────────

def _fetch_jobicy(keyword: str) -> list[dict]:
    results = []
    try:
        url = "https://jobicy.com/api/v1/remote-jobs"
        params = {"tag": keyword.lower().replace(" ", "-"), "count": 50}
        resp = requests.get(url, params=params, timeout=15)
        if resp.status_code in (401, 403, 429):
            return []
        resp.raise_for_status()
        cutoff = datetime.now(timezone.utc) - timedelta(days=config.SEARCH_RADIUS_DAYS)
        for item in resp.json().get("jobs", []):
            pub = item.get("pubDate", "")
            posted = None
            if pub:
                try:
                    posted = datetime.strptime(pub, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
            if posted and posted < cutoff:
                continue
            results.append({
                "title": item.get("jobTitle", ""),
                "company": item.get("companyName", ""),
                "location": item.get("jobGeo", "Remote"),
                "url": item.get("url", ""),
                "description": item.get("jobExcerpt", "") + " " + item.get("jobDescription", ""),
                "date_posted": posted,
                "source": "jobicy",
            })
    except Exception as e:
        logger.warning("Jobicy fetch failed for '%s': %s", keyword, e)
    return results


# ── Source: Simplify Jobs (best free internship aggregator) ──────────────────

def _fetch_simplify_internships() -> list[dict]:
    """
    Fetch from Simplify Jobs GitHub repo — they maintain a live list of
    SWE/AI internships updated daily. This is the #1 source for US tech internships.
    """
    results = []
    urls = [
        "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json",
        "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    ]
    for url in urls:
        try:
            resp = requests.get(url, timeout=20)
            if resp.status_code != 200:
                continue
            listings = resp.json()
            for item in listings:
                if not item.get("is_visible", True):
                    continue
                # Only US jobs
                locations = item.get("locations", [])
                if locations and not any(
                    "us" in loc.lower() or "remote" in loc.lower() or "united states" in loc.lower()
                    for loc in locations
                ):
                    continue
                title = item.get("title", "")
                company = item.get("company_name", "")
                # listings.json gives "url" as a string; tolerate a list too.
                raw_url = item.get("url") or ""
                if isinstance(raw_url, (list, tuple)):
                    raw_url = next((u for u in raw_url if u), "")
                apply_url = raw_url.strip() if isinstance(raw_url, str) else ""
                if not apply_url.startswith(("http://", "https://")):
                    continue
                if item.get("active") is False:
                    continue
                location = ", ".join(locations[:2]) if locations else "United States"
                # Don't set date_posted for Simplify — is_visible=True is the freshness gate.
                # Setting a date would trigger the pool's 3-day filter and drop all listings.
                posted = None
                results.append({
                    "title": title,
                    "company": company,
                    "location": location,
                    "url": apply_url,
                    "description": f"{title} at {company}. Location: {location}.",
                    "date_posted": posted,
                    "source": "simplify",
                })
        except Exception as e:
            logger.warning("Simplify fetch failed for %s: %s", url, e)

    logger.info("Simplify: %d internship listings", len(results))
    return results


# ── Source: LinkedIn internship search (free guest API) ───────────────────────

def _fetch_linkedin_internships() -> list[dict]:
    intern_keywords = [
        "Software Engineering Intern",
        "AI Intern",
        "Machine Learning Intern",
        "SWE Intern",
        "Software Developer Intern",
    ]
    results: list[dict] = []
    for kw in intern_keywords:
        batch = _fetch_linkedin(kw, max_results=25)
        for r in batch:
            r["source"] = "linkedin-intern"
        results.extend(batch)
        time.sleep(2)
    logger.info("LinkedIn internships (guest): %d total listings", len(results))
    return results


# ── Source: Indeed internship search ──────────────────────────────────────────

def _fetch_indeed_internships() -> list[dict]:
    """Indeed RSS specifically for internships."""
    results = []
    intern_queries = [
        "software engineering intern",
        "AI intern machine learning",
        "software developer intern OPT",
        "IT intern technology",
    ]
    for query in intern_queries:
        try:
            import xml.etree.ElementTree as ET
            from email.utils import parsedate_to_datetime
            rss_url = (
                "https://www.indeed.com/rss?"
                f"q={quote_plus(query)}"
                "&l=United+States"
                "&jt=internship"
                "&fromage=7"
                "&sort=date"
                "&limit=25"
            )
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            resp = requests.get(rss_url, headers=headers, timeout=20)
            if resp.status_code != 200:
                continue
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                url = (item.findtext("link") or "").strip()
                description = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
                pub_date = item.findtext("pubDate") or ""
                company, location = "", "United States"
                if " - " in title:
                    parts = title.split(" - ")
                    title = parts[0].strip()
                    if len(parts) >= 3:
                        company, location = parts[1].strip(), parts[2].strip()
                    elif len(parts) == 2:
                        company = parts[1].strip()
                posted = None
                if pub_date:
                    try:
                        posted = parsedate_to_datetime(pub_date)
                    except Exception:
                        pass
                if title and url:
                    results.append({
                        "title": title, "company": company,
                        "location": location, "url": url,
                        "description": description,
                        "date_posted": posted, "source": "indeed-intern",
                    })
        except Exception as e:
            logger.warning("Indeed internship RSS failed for '%s': %s", query, e)

    logger.info("Indeed internships: %d listings", len(results))
    return results


# ── Source: JSearch via RapidAPI (wraps Indeed + LinkedIn + more) ─────────────

def _fetch_jsearch(keyword: str, user_keys: dict | None = None) -> list[dict]:
    raw_key = (user_keys or {}).get("rapidapi_key", "") or config.RAPIDAPI_KEY
    api_key = raw_key.encode("ascii", errors="ignore").decode().strip()
    if not api_key or "your_rapidapi" in api_key.lower():
        return []
    results = []
    try:
        url = "https://jsearch.p.rapidapi.com/search"
        headers = {
            "X-RapidAPI-Key": api_key,
            "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
        }
        params = {
            "query": f"{keyword} OPT sponsorship USA",
            "page": "1",
            "num_pages": "3",
            "date_posted": "week",
            "employment_types": "FULLTIME,INTERN",
            "country": "us",
        }
        resp = requests.get(url, headers=headers, params=params, timeout=20)
        resp.raise_for_status()
        for item in resp.json().get("data", []):
            posted_ts = item.get("job_posted_at_timestamp")
            posted = datetime.fromtimestamp(posted_ts, tz=timezone.utc) if posted_ts else None
            results.append({
                "title": item.get("job_title", ""),
                "company": item.get("employer_name", ""),
                "location": f"{item.get('job_city', '')}, {item.get('job_state', '')}".strip(", "),
                "url": item.get("job_apply_link", item.get("job_google_link", "")),
                "description": item.get("job_description", ""),
                "date_posted": posted,
                "source": f"jsearch/{item.get('job_publisher', 'unknown').lower()}",
            })
    except Exception as e:
        logger.warning("JSearch failed for '%s': %s", keyword, e)
    return results


# ── Main entry point ──────────────────────────────────────────────────────────

def discover_jobs(user_id: str = "", user_keys: dict | None = None, keywords: list[str] | None = None, visa_status: str = "f1") -> list[str]:
    """
    Phase 1 — Scrape stale sources into the global raw_jobs pool.
    Phase 2 — Assign pool listings to this user (score + copy to jobs table).

    Skips scraping any source/keyword that was fetched within POOL_MAX_AGE_HOURS.
    Returns list of job_ids for newly assigned OPT-compatible jobs for this user.
    """
    session = get_session()

    # Admin (no user_id) uses the global default keywords.
    # Regular users must have keywords saved in Settings — exit early if none.
    if not user_id:
        search_keywords = config.SEARCH_KEYWORDS
    else:
        search_keywords = keywords or []
        if not search_keywords:
            logger.warning("No keywords configured for user %s — skipping scrape. "
                           "Add keywords in Settings → Scrape Keywords.", user_id)
            session.close()
            return []

    # ── Phase 1: fill the pool ────────────────────────────────────────────────

    # Fixed internship sources — only for F1 / CPT / OPT users
    _visa_needs_intern_sources = visa_status in ("f1", "cpt", "opt")
    if _visa_needs_intern_sources:
        if not _is_fresh(session, "__simplify__"):
            logger.info("─── Simplify Jobs (cache miss — scraping) ───")
            raw = _fetch_simplify_internships()
            added = sum(_save_to_pool(session, r) for r in raw)
            _mark_scraped(session, "__simplify__", added)
            logger.info("Simplify: %d new in pool (of %d fetched)", added, len(raw))
        else:
            logger.info("─── Simplify Jobs (cache hit — reusing pool) ───")

        if not _is_fresh(session, "__linkedin_intern__"):
            logger.info("─── LinkedIn internships (cache miss — scraping) ───")
            raw = _fetch_linkedin_internships()
            added = sum(_save_to_pool(session, r) for r in raw)
            _mark_scraped(session, "__linkedin_intern__", added)
            logger.info("LinkedIn-intern: %d new in pool (of %d fetched)", added, len(raw))
        else:
            logger.info("─── LinkedIn internships (cache hit — reusing pool) ───")

        if not _is_fresh(session, "__indeed_intern__"):
            logger.info("─── Indeed internships (cache miss — scraping) ───")
            raw = _fetch_indeed_internships()
            added = sum(_save_to_pool(session, r) for r in raw)
            _mark_scraped(session, "__indeed_intern__", added)
        else:
            logger.info("─── Indeed internships (cache hit — reusing pool) ───")

    for keyword in search_keywords:
        cache_key = f"kw:{keyword}"
        if not _is_fresh(session, cache_key):
            logger.info("─── Scraping keyword: %s ───", keyword)
            all_raw: list[dict] = []
            all_raw.extend(_fetch_linkedin(keyword))
            all_raw.extend(_fetch_indeed(keyword))
            all_raw.extend(_fetch_remotive(keyword))
            all_raw.extend(_fetch_jobicy(keyword))
            all_raw.extend(_fetch_jsearch(keyword, user_keys=user_keys))
            added = sum(_save_to_pool(session, r) for r in all_raw)
            _mark_scraped(session, cache_key, added)
            logger.info("Keyword '%s': %d new in pool (of %d fetched)", keyword, added, len(all_raw))
            time.sleep(1)
        else:
            logger.info("─── %s (cache hit — reusing pool) ───", keyword)

    # ── Phase 2: assign pool to this user ─────────────────────────────────────

    pool_jobs = _get_pool_jobs(session)
    logger.info("Pool size (last %dh): %d listings — assigning to user %s",
                POOL_MAX_AGE_HOURS, len(pool_jobs), user_id or "anon")

    new_job_ids = _assign_to_user(session, pool_jobs, user_id)
    session.close()

    logger.info("New jobs assigned to user: %d", len(new_job_ids))
    return new_job_ids
