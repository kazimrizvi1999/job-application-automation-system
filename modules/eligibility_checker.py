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
    text_lower = text.lower()
    # Check positive signals first — if a positive signal contains a negative substring,
    # the positive wins (e.g. "no sponsorship required for OPT" is a positive signal)
    for pos in OPT_KEYWORDS_POSITIVE:
        if pos in text_lower:
            return 30.0, f"OPT friendly signal: '{pos}'"
    # Only check negatives if no positive signal matched
    for neg in OPT_KEYWORDS_NEGATIVE:
        if neg in text_lower:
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


def score_job(job: Job) -> dict:
    text = f"{job.title} {job.description}"

    skill_score, matched_skills = _score_skills(text)
    opt_score, opt_reason = _score_opt(text)
    seniority_score, seniority_reason = _score_seniority(text)
    industry_score, industry_reason = _score_industry(text)
    role_score, role_reason = _score_role_match(job.title)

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


def check_eligibility(job_ids: list[str]) -> tuple[list[str], list[str]]:
    """Score all pending jobs by ID. Returns (qualified_ids, skipped_ids)."""
    session = get_session()
    qualified = []
    skipped = []

    db_jobs = session.query(Job).filter(
        Job.job_id.in_(job_ids),
        Job.status == "pending"
    ).all()

    for job in db_jobs:
        breakdown = score_job(job)
        score = breakdown["total"]

        job.match_score = score
        job.score_breakdown = json.dumps(breakdown)

        if score >= config.MIN_MATCH_SCORE:
            job.status = "qualified"
            qualified.append(job.job_id)
            logger.info("QUALIFIED [%.0f] %s @ %s", score, job.title, job.company)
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
            event="scored",
            detail=f"Score: {score}/100. Breakdown: {json.dumps(breakdown)}"
        )
        session.add(log)

    session.commit()
    session.close()
    return qualified, skipped
