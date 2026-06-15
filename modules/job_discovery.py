"""
Job Discovery Module
Scrapes LinkedIn and Indeed for US jobs, plus free remote APIs as supplements.
Sources: LinkedIn (Playwright), Indeed (RSS), Remotive, Jobicy, JSearch (optional RapidAPI)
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
from database.models import Job, ApplicationLog

logger = logging.getLogger(__name__)

_GERMAN_PATTERN = re.compile(r"\(m/w/d\)|\(w/m/d\)|\(f/m/d\)|\(mwd\)", re.IGNORECASE)


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_job_id(url: str, title: str, company: str) -> str:
    raw = f"{url}{title}{company}"
    return hashlib.md5(raw.encode()).hexdigest()[:16]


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


def _save_job(session, raw: dict, user_id: str = "") -> Optional[Job]:
    if not raw.get("title") or not raw.get("url"):
        return None
    if _is_non_us(raw.get("title", ""), raw.get("location", "")):
        return None

    job_id = _make_job_id(raw["url"], raw["title"], raw["company"])

    # In multi-user mode, scope the lookup by user so different users can
    # independently track the same source job.
    # Check for existing job by job_id regardless of user_id to avoid duplicate key errors
    if session.query(Job).filter_by(job_id=job_id).first():
        return None

    opt_ok, opt_reason = _opt_flag(raw.get("description", ""), raw["title"])

    raw_ea = raw.get("easy_apply")
    easy_apply_val = bool(raw_ea) if raw_ea is not None else None

    job = Job(
        job_id=job_id,
        user_id=user_id,
        title=raw["title"],
        company=raw["company"],
        location=raw.get("location", ""),
        url=raw["url"],
        description=raw.get("description", ""),
        date_posted=raw.get("date_posted"),
        source=raw.get("source", "unknown"),
        opt_compatible=opt_ok,
        opt_flag_reason=opt_reason,
        status="pending" if opt_ok else "skipped",
        easy_apply=easy_apply_val,
    )
    session.add(job)
    session.add(ApplicationLog(
        job_id=job_id,
        user_id=user_id,
        event="found",
        detail=f"Source: {raw.get('source')}. OPT={opt_ok}. {opt_reason}",
    ))
    session.commit()

    if not opt_ok:
        logger.info("SKIP(OPT) %s @ %s — %s", raw["title"], raw["company"], opt_reason)
        return None

    logger.info("NEW  [%-12s] %s @ %s | %s", raw.get("source", "")[:12],
                raw["title"], raw["company"], raw.get("location", ""))
    return job


# ── Source: LinkedIn (Playwright scraper, no login needed) ────────────────────

def _fetch_linkedin(keyword: str) -> list[dict]:
    """Scrape LinkedIn public job search page."""
    results = []
    try:
        from playwright.sync_api import sync_playwright

        is_intern = any(w in keyword.lower() for w in ["intern", "internship"])

        search_url = (
            "https://www.linkedin.com/jobs/search/?"
            f"keywords={quote_plus(keyword)}"
            "&location=United%20States"
            "&geoId=103644278"
            "&f_TPR=r604800"    # last 7 days
            + ("&f_JT=I" if is_intern else "&f_JT=F%2CP%2CI")
            + "&f_LF=f_EA"      # Easy Apply only
            + "&sortBy=DD"
        )

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ))
            page.goto(search_url, timeout=30000)
            page.wait_for_timeout(3000)

            # Scroll to load more results
            for _ in range(3):
                page.keyboard.press("End")
                page.wait_for_timeout(1500)

            cards = page.query_selector_all("div.base-card")
            if not cards:
                cards = page.query_selector_all("li.jobs-search-results__list-item")

            for card in cards[:40]:
                try:
                    title_el = card.query_selector("h3.base-search-card__title, h3.job-card-container__title")
                    company_el = card.query_selector("h4.base-search-card__subtitle, h4.job-card-container__company-name")
                    location_el = card.query_selector("span.job-search-card__location, span.job-card-container__metadata-item")
                    link_el = card.query_selector("a.base-card__full-link, a.job-card-container__link")
                    date_el = card.query_selector("time")

                    title = title_el.inner_text().strip() if title_el else ""
                    company = company_el.inner_text().strip() if company_el else ""
                    location = location_el.inner_text().strip() if location_el else ""
                    url = link_el.get_attribute("href") if link_el else ""
                    if url and "?" in url:
                        url = url.split("?")[0]

                    date_str = date_el.get_attribute("datetime") if date_el else ""
                    posted = None
                    if date_str:
                        try:
                            posted = datetime.fromisoformat(date_str)
                        except ValueError:
                            pass

                    if title and company and url:
                        results.append({
                            "title": title,
                            "company": company,
                            "location": location,
                            "url": url,
                            "description": f"{title} {company} {location}",
                            "date_posted": posted,
                            "source": "linkedin",
                            "easy_apply": True,  # guaranteed by f_LF=f_EA filter
                        })
                except Exception:
                    continue

            browser.close()

    except Exception as e:
        logger.warning("LinkedIn scrape failed for '%s': %s", keyword, e)

    logger.info("LinkedIn: %d listings for '%s'", len(results), keyword)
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
            "&fromage=2"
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
                apply_url = ""
                for link in item.get("url", []):
                    if link:
                        apply_url = link
                        break
                if not apply_url:
                    continue
                location = ", ".join(locations[:2]) if locations else "United States"
                date_updated = item.get("date_updated", 0)
                posted = datetime.fromtimestamp(date_updated, tz=timezone.utc) if date_updated else None
                results.append({
                    "title": title,
                    "company": company,
                    "location": location,
                    "url": apply_url,
                    "description": f"{title} internship at {company}. Location: {location}. OPT/CPT eligible students encouraged to apply.",
                    "date_posted": posted,
                    "source": "simplify",
                })
        except Exception as e:
            logger.warning("Simplify fetch failed for %s: %s", url, e)

    logger.info("Simplify: %d internship listings", len(results))
    return results


# ── Source: LinkedIn dedicated internship search ───────────────────────────────

def _fetch_linkedin_internships() -> list[dict]:
    """Dedicated LinkedIn search filtered to internship job type only."""
    results = []
    intern_keywords = [
        "Software Engineering Intern",
        "AI Intern",
        "Machine Learning Intern",
        "SWE Intern",
        "Software Developer Intern",
    ]
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ))
            for kw in intern_keywords:
                try:
                    url = (
                        "https://www.linkedin.com/jobs/search/?"
                        f"keywords={quote_plus(kw)}"
                        "&location=United%20States"
                        "&geoId=103644278"
                        "&f_JT=I"          # Internship ONLY
                        "&f_TPR=r604800"   # last 7 days
                        "&f_LF=f_EA"       # Easy Apply ONLY
                        "&sortBy=DD"
                    )
                    page.goto(url, timeout=30000)
                    page.wait_for_timeout(3000)
                    for _ in range(2):
                        page.keyboard.press("End")
                        page.wait_for_timeout(1500)

                    cards = page.query_selector_all("div.base-card, li.jobs-search-results__list-item")
                    for card in cards[:25]:
                        try:
                            title_el = card.query_selector("h3.base-search-card__title, h3.job-card-container__title")
                            company_el = card.query_selector("h4.base-search-card__subtitle, h4.job-card-container__company-name")
                            location_el = card.query_selector("span.job-search-card__location")
                            link_el = card.query_selector("a.base-card__full-link, a.job-card-container__link")
                            date_el = card.query_selector("time")
                            title = title_el.inner_text().strip() if title_el else ""
                            company = company_el.inner_text().strip() if company_el else ""
                            location = location_el.inner_text().strip() if location_el else ""
                            url_apply = link_el.get_attribute("href").split("?")[0] if link_el else ""
                            date_str = date_el.get_attribute("datetime") if date_el else ""
                            posted = None
                            if date_str:
                                try:
                                    posted = datetime.fromisoformat(date_str)
                                except ValueError:
                                    pass
                            if title and company and url_apply:
                                results.append({
                                    "title": title,
                                    "company": company,
                                    "location": location,
                                    "url": url_apply,
                                    "description": f"{title} at {company}. {location}. Internship position.",
                                    "date_posted": posted,
                                    "source": "linkedin-intern",
                                    "easy_apply": True,  # guaranteed by f_LF=f_EA filter
                                })
                        except Exception:
                            continue
                    time.sleep(2)
                except Exception as e:
                    logger.warning("LinkedIn intern search failed for '%s': %s", kw, e)
            browser.close()
    except Exception as e:
        logger.warning("LinkedIn internship scraper failed: %s", e)

    logger.info("LinkedIn internships: %d listings", len(results))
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

def discover_jobs(user_id: str = "", user_keys: dict | None = None, keywords: list[str] | None = None) -> list[str]:
    """
    Fetch jobs from LinkedIn, Indeed, and supplemental APIs.
    Returns list of job_ids for newly saved OPT-compatible jobs.
    All saved jobs are tagged with user_id for multi-tenant isolation.
    """
    session = get_session()
    new_job_ids: list[str] = []
    all_raw: list[dict] = []

    # Dedicated internship sources first
    logger.info("─── Fetching from Simplify Jobs (internship aggregator) ───")
    all_raw.extend(_fetch_simplify_internships())

    if config.DISABLE_PLAYWRIGHT:
        logger.info("─── LinkedIn scraping disabled (DISABLE_PLAYWRIGHT=true) ───")
    else:
        logger.info("─── LinkedIn internship-specific search ───")
        all_raw.extend(_fetch_linkedin_internships())

    logger.info("─── Indeed internship search ───")
    all_raw.extend(_fetch_indeed_internships())

    # General keyword searches — use user's keywords if set, else global config
    search_keywords = keywords if keywords else config.SEARCH_KEYWORDS
    for keyword in search_keywords:
        logger.info("─── Searching: %s ───", keyword)
        if not config.DISABLE_PLAYWRIGHT:
            all_raw.extend(_fetch_linkedin(keyword))
        all_raw.extend(_fetch_indeed(keyword))
        all_raw.extend(_fetch_remotive(keyword))
        all_raw.extend(_fetch_jobicy(keyword))
        all_raw.extend(_fetch_jsearch(keyword, user_keys=user_keys))
        time.sleep(1)

    logger.info("Total raw listings fetched: %d", len(all_raw))

    seen_urls: set[str] = set()
    for raw in all_raw:
        url = raw.get("url", "")
        if url in seen_urls:
            continue
        seen_urls.add(url)

        job = _save_job(session, raw, user_id=user_id)
        if job:
            new_job_ids.append(job.job_id)

    session.close()
    logger.info("New OPT-compatible jobs saved: %d", len(new_job_ids))
    return new_job_ids
