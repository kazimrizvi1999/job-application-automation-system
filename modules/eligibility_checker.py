"""
Job Eligibility Checker
Scores each new job 0-100 and marks it qualified (>=60) or skipped.
"""

import json
import logging
import re

import config
from database.db import get_session
from database.models import Job, ApplicationLog

logger = logging.getLogger(__name__)

# Skills to match (with weights)
SKILL_KEYWORDS = {
    # Core SWE skills from resume
    "javascript": 8, "typescript": 7, "python": 8, "java": 6, "c#": 5,
    "react": 8, "reactjs": 8, "angular": 7, "node.js": 7, "nodejs": 7,
    "express": 5, "next.js": 6, "vue": 5,
    "spring boot": 6, "spring": 5, "asp.net": 5, "flask": 5,
    "rest api": 6, "restful": 6, "graphql": 5, "api": 4,
    "mongodb": 6, "sql": 6, "postgresql": 5, "mysql": 5,
    "git": 4, "docker": 5, "kubernetes": 5, "aws": 6, "azure": 5, "gcp": 5,
    "ci/cd": 4, "agile": 3, "scrum": 3,
    "tailwind": 4, "css": 3, "html": 3,
    # AI/ML skills
    "machine learning": 8, "deep learning": 7, "neural network": 7,
    "tensorflow": 7, "pytorch": 7, "llm": 8, "large language model": 8,
    "generative ai": 8, "gpt": 6, "langchain": 7, "rag": 7,
    "nlp": 6, "computer vision": 6, "mlops": 7, "hugging face": 6,
    "scikit-learn": 5, "pandas": 5, "numpy": 5,
    "openai": 6, "anthropic": 6, "fine-tuning": 6,
}

OPT_KEYWORDS_POSITIVE = config.OPT_POSITIVE_SIGNALS
OPT_KEYWORDS_NEGATIVE = config.OPT_NEGATIVE_SIGNALS

# Expanded sponsorship signal lists for check_sponsorship()
SPONSORSHIP_POSITIVE = [
    "will sponsor", "open to sponsorship", "visa sponsorship provided",
    "provides visa sponsorship", "h1b", "h-1b", "h1-b",
    "opt", "stem opt", "cpt", "f1", "f-1", "f-1 visa",
    "sponsorship available", "visa support", "work authorization provided",
    "immigration support", "will provide sponsorship", "sponsorship considered",
    "open to all work authorizations", "all work authorization types considered",
]

SPONSORSHIP_NEGATIVE = [
    "must be authorized to work", "no sponsorship available",
    "no sponsorship", "will not sponsor", "cannot sponsor",
    "us citizen or permanent resident only", "us citizens only",
    "must be a us citizen", "permanent resident only",
    "clearance required", "security clearance", "secret clearance",
    "top secret clearance", "must hold active clearance",
    "green card holder", "green card required",
    "does not offer sponsorship", "not able to provide sponsorship",
    "unable to offer sponsorship", "sponsorship is not available",
]

VISA_TYPES = ["opt", "cpt", "h1b", "h-1b", "f1", "f-1", "stem opt"]


def _load_seniority_lists():
    import json
    from pathlib import Path
    settings_path = Path(__file__).parent.parent / "settings.json"
    if settings_path.exists():
        s = json.loads(settings_path.read_text())
        return s.get("preferred_seniority", []), s.get("excluded_seniority", [])
    return (
        ["entry level", "entry-level", "junior", "0-2 years", "1-3 years",
         "recent graduate", "new grad", "associate", "intern", "internship",
         "co-op", "coop", "trainee", "graduate"],
        ["senior", "sr.", "lead", "principal", "director",
         "7+ years", "10+ years", "5+ years", "vp ", "vice president"]
    )


SENIORITY_POSITIVE, SENIORITY_NEGATIVE = _load_seniority_lists()

PREFERRED_INDUSTRIES = config.PREFERRED_INDUSTRIES

CANDIDATE_PROFILE = {
    "years_experience": 3,  # ~4 yrs total but overlapping/part-time; conservative estimate
}

# Hard-disqualifying keyword clusters — if 3+ from the same cluster appear in required skills,
# the role is out of scope regardless of score.
DISQUALIFYING_CLUSTERS = {
    "deep_mlops":     ["spark", "hive", "airflow", "kubernetes", "mlops", "scala", "hadoop", "flink"],
    "infrastructure": ["terraform", "ansible", "puppet", "chef", "sre", "site reliability", "devops", "linux kernel"],
    "data_eng_heavy": ["databricks", "redshift", "snowflake", "dbt", "etl pipeline", "data warehouse", "kafka"],
}

SWEET_SPOT_TITLE_KEYWORDS = [
    "full-stack", "full stack", "software engineer", "ai engineer",
    "ml engineer", "machine learning engineer", "web developer",
    "backend engineer", "frontend engineer", "llm", "generative ai", "rag",
]

SWEET_SPOT_BODY_KEYWORDS = [
    "llm", "large language model", "generative ai", "rag", "langchain",
    "react", "node.js", "python", "full stack", "full-stack",
]


def check_sponsorship(job: "Job") -> dict:  # noqa: F821
    """
    Score a job's visa/sponsorship signals. Returns:
      sponsorship_score: int (+1 per positive signal, -1 per negative)
      recommendation: "apply" | "skip" | "check manually"
      positive_signals: list of matched positive keywords
      negative_signals: list of matched negative keywords
      visa_types_mentioned: list of visa types found in the text
    """
    text = f"{job.title} {job.description or ''}".lower()
    score = 0
    matched_positive = []
    matched_negative = []

    for kw in SPONSORSHIP_POSITIVE:
        if kw in text:
            score += 1
            matched_positive.append(kw)

    for kw in SPONSORSHIP_NEGATIVE:
        if kw in text:
            score -= 1
            matched_negative.append(kw)

    if score > 0:
        recommendation = "apply"
    elif score < 0:
        recommendation = "skip"
    else:
        recommendation = "check manually"

    return {
        "sponsorship_score": score,
        "recommendation": recommendation,
        "positive_signals": matched_positive,
        "negative_signals": matched_negative,
        "visa_types_mentioned": [v for v in VISA_TYPES if v in text],
    }


def is_good_fit(job: "Job") -> dict:  # noqa: F821
    """Hard pre-filter before scoring. Returns instantly on disqualifying signals."""
    title = job.title.lower()
    description = (job.description or "").lower()
    combined = f"{title} {description}"

    red_flags = []

    # Years of experience: extract from description with regex (e.g. "5+ years", "3-5 years")
    years_matches = re.findall(r"(\d+)\+?\s*(?:to\s*\d+\s*)?years?\s+(?:of\s+)?experience", combined)
    if years_matches:
        required_years = max(int(y) for y in years_matches)
        if required_years > CANDIDATE_PROFILE["years_experience"] + 1:  # +1 tolerance
            red_flags.append(f"Requires {required_years}+ yrs experience, candidate has {CANDIDATE_PROFILE['years_experience']}")

    # Disqualifying skill clusters — check against full description text, case-insensitive
    for cluster_name, cluster_keywords in DISQUALIFYING_CLUSTERS.items():
        matches = [k for k in cluster_keywords if re.search(r"\b" + re.escape(k) + r"\b", combined)]
        if len(matches) >= 3:
            red_flags.append(f"Out-of-scope cluster '{cluster_name}': {matches}")

    # Sweet spot detection — title OR body
    title_match = any(k in title for k in SWEET_SPOT_TITLE_KEYWORDS)
    body_match  = any(k in description for k in SWEET_SPOT_BODY_KEYWORDS)

    return {
        "apply": len(red_flags) == 0,
        "red_flags": red_flags,
        "sweet_spot_match": title_match or body_match,
        "recommendation": "SKIP" if red_flags else "APPLY",
    }


def _score_skills(text: str) -> tuple[float, dict]:
    text_lower = text.lower()
    matched = {}
    for skill, weight in SKILL_KEYWORDS.items():
        # Use word boundary matching to avoid "bi" matching "ability", etc.
        pattern = r"\b" + re.escape(skill) + r"\b"
        if re.search(pattern, text_lower):
            matched[skill] = weight
    raw = sum(matched.values())
    max_possible = 50
    score = min(raw / max_possible * 35, 35)   # max 35 pts
    return round(score, 1), matched


def _score_opt(text: str) -> tuple[float, str]:
    import re as _re
    text_lower = text.lower()

    def _matches(phrase: str) -> bool:
        # Single-word phrases use word boundaries; multi-word phrases use substring
        if " " in phrase:
            return phrase in text_lower
        return bool(_re.search(r"\b" + _re.escape(phrase) + r"\b", text_lower))

    # Check positive signals first — if a positive signal contains a negative substring,
    # the positive wins (e.g. "no sponsorship required for OPT" is a positive signal)
    for pos in OPT_KEYWORDS_POSITIVE:
        if _matches(pos):
            return 30.0, f"OPT friendly signal: '{pos}'"
    # Only check negatives if no positive signal matched
    for neg in OPT_KEYWORDS_NEGATIVE:
        if _matches(neg):
            return 0.0, f"OPT blocker: '{neg}'"
    # No mention — neutral, partial credit
    return 15.0, "No explicit OPT mention (neutral)"


def _score_seniority(text: str) -> tuple[float, str]:
    # Reload from settings.json each time so UI edits take effect immediately
    pos_list, neg_list = _load_seniority_lists()
    text_lower = text.lower()
    for neg in neg_list:
        if neg in text_lower:
            return 0.0, f"Senior role: '{neg}'"
    for pos in pos_list:
        if pos in text_lower:
            return 20.0, f"Entry-level signal: '{pos}'"
    return 10.0, "Seniority level unclear"


def _score_industry(text: str) -> tuple[float, str]:
    text_lower = text.lower()
    for ind in PREFERRED_INDUSTRIES:
        if ind in text_lower:
            return 10.0, f"Preferred industry: '{ind}'"
    return 5.0, "Industry not detected"


def _score_role_match(title: str) -> tuple[float, str]:
    title_lower = title.lower()
    # Internship titles get a big bonus — they ARE entry level by definition
    if any(w in title_lower for w in ["intern", "internship", "co-op", "coop"]):
        return 20.0, f"Internship position (entry-level by definition)"
    for role in config.TARGET_ROLES:
        if role in title_lower:
            return 5.0, f"Title matches target role: '{role}'"
    return 0.0, "Title does not directly match target roles"


_VISA_NEEDS_OPT_SCORE = {"f1", "cpt", "opt", "h1b"}


def score_job(job: Job, visa_status: str = "f1") -> dict:
    text = f"{job.title} {job.description}"

    skill_score, matched_skills = _score_skills(text)
    seniority_score, seniority_reason = _score_seniority(text)
    industry_score, industry_reason = _score_industry(text)
    role_score, role_reason = _score_role_match(job.title)

    if visa_status in _VISA_NEEDS_OPT_SCORE:
        opt_score, opt_reason = _score_opt(text)
    else:
        # Working professional / other — no visa restriction scoring, redistribute points
        opt_score, opt_reason = 20.0, "Visa scoring not applicable for this user type"

    total = skill_score + opt_score + seniority_score + industry_score + role_score
    total = round(min(total, 100), 1)

    breakdown = {
        "total": total,
        "skills": {"score": skill_score, "matched": list(matched_skills.keys())},
        "opt_compatibility": {"score": opt_score, "reason": opt_reason},
        "seniority": {"score": seniority_score, "reason": seniority_reason},
        "industry": {"score": industry_score, "reason": industry_reason},
        "role_match": {"score": role_score, "reason": role_reason},
    }
    return breakdown


def check_eligibility(job_ids: list[str], user_id: str = "", visa_status: str = "f1") -> tuple[list[str], list[str]]:
    """Score all pending jobs by ID. Returns (qualified_ids, skipped_ids)."""
    session = get_session()
    qualified = []
    skipped = []

    db_jobs = session.query(Job).filter(
        Job.job_id.in_(job_ids),
        Job.status == "pending"
    ).all()

    for job in db_jobs:
        # Hard pre-filter — skip before scoring if role is clearly out of scope
        fit = is_good_fit(job)
        if not fit["apply"]:
            job.status = "skipped"
            job.match_score = 0
            job.skip_reason = "Hard filter: " + " | ".join(fit["red_flags"])
            skipped.append(job.job_id)
            logger.info("SKIP [hard] %s @ %s — %s", job.title, job.company, job.skip_reason)
            session.add(ApplicationLog(job_id=job.job_id, user_id=user_id or job.user_id, event="scored",
                                       detail=f"Hard skip: {job.skip_reason}"))
            continue

        breakdown = score_job(job, visa_status=visa_status)
        score = breakdown["total"]

        job.match_score = score
        job.score_breakdown = json.dumps(breakdown)

        if score >= config.MIN_MATCH_SCORE:
            job.status = "qualified"
            qualified.append(job.job_id)
            logger.info("QUALIFIED [%.0f] %s @ %s%s", score, job.title, job.company,
                        " [sweet spot]" if fit["sweet_spot_match"] else "")
        else:
            job.status = "skipped"
            reasons = [
                breakdown["opt_compatibility"]["reason"],
                breakdown["seniority"]["reason"],
                f"Skills matched: {', '.join(breakdown['skills']['matched']) or 'none'}",
            ]
            job.skip_reason = f"Score {score}/100 < {config.MIN_MATCH_SCORE}. " + " | ".join(reasons)
            skipped.append(job.job_id)
            logger.info("SKIP   [%.0f] %s @ %s — %s", score, job.title, job.company, job.skip_reason)

        log = ApplicationLog(
            job_id=job.job_id,
            user_id=user_id or job.user_id,
            event="scored",
            detail=f"Score: {score}/100. Breakdown: {json.dumps(breakdown)}"
        )
        session.add(log)

    session.commit()
    session.close()
    return qualified, skipped
